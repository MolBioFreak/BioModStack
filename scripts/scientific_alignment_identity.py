"""Narrow alignment role gate; no chain-order or sequence-based authority."""


def validate_scientific_revision(revision):
    if revision is not None and (type(revision) is not int or revision != 1):
        raise ValueError('Unsupported core protein scientific contract revision')


def validate_scientific_roles(ref_chain_ids, mobile_structure, binder, target, *, chain_map=None):
    """Validate all roles before mutating; remaps are explicit producer/request input.

    Chain maps are complete source-chain -> output-chain bijections. Identity
    mappings need not be supplied when source chains already match roles.
    """
    roles = list(binder) + list(target)
    if not binder or not target or any(not isinstance(c, str) or not c for c in roles) or len(set(roles)) != len(roles):
        raise ValueError('Missing, duplicate, or overlapping binder/target roles')
    ref_ids = list(ref_chain_ids)
    models = list(mobile_structure.get_models())
    if len(models) != 1 or len(set(ref_ids)) != len(ref_ids):
        raise ValueError('Ambiguous model/chain instances for roles')
    model = models[0]
    chains = list(model.get_chains())
    ids = [c.id for c in chains]
    mapping = {c: c for c in ids} if chain_map is None else chain_map
    if not isinstance(mapping, dict) or set(mapping) != set(ids) or any(not isinstance(c, str) or not c for c in mapping.values()) or len(set(mapping.values())) != len(ids):
        raise ValueError('Missing or ambiguous explicit chain map')
    required = set(roles)
    if not required <= set(ref_ids) or not required <= set(mapping.values()):
        raise ValueError('Binder/target roles missing after explicit chain map; no shared-chain fallback')
    # Detach before assigning to permit swaps without Biopython dictionary collisions.
    for chain in chains:
        model.detach_child(chain.id)
    for chain, source_id in zip(chains, ids):
        chain.id = mapping[source_id]
        model.add(chain)
    if not required <= {c.id for c in model}:
        raise ValueError('Binder/target roles invalid after remap')

def validate_residue_identities_schema(residue_identities):
    """Validate producer-emitted per-chain 1-based -> author residue identities."""
    if not isinstance(residue_identities, dict) or not residue_identities:
        raise ValueError('Explicit residue_identities must be a non-empty object')
    normalized = {}
    for chain_id, entries in residue_identities.items():
        if not isinstance(chain_id, str) or not chain_id or chain_id != chain_id.strip():
            raise ValueError('Invalid chain ID in explicit residue_identities')
        if not isinstance(entries, list) or not entries:
            raise ValueError(f'Invalid residue identity list for chain {chain_id}')
        seen_keys = set()
        chain_rows = []
        for item in entries:
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                raise ValueError(f'Invalid residue identity tuple for chain {chain_id}')
            resseq, icode, resname = item
            if isinstance(resseq, bool) or not isinstance(resseq, int):
                raise ValueError(f'Invalid author residue number for chain {chain_id}')
            if not isinstance(icode, str) or len(icode.strip()) > 1:
                raise ValueError(f'Invalid author insertion code for chain {chain_id}')
            if not isinstance(resname, str) or not resname.strip():
                raise ValueError(f'Invalid residue name for chain {chain_id}')
            norm_ic = icode.strip()
            norm_rn = resname.strip().upper()
            key = (resseq, norm_ic)
            if key in seen_keys:
                raise ValueError(f'Duplicate author residue identity {key} in chain {chain_id}')
            seen_keys.add(key)
            chain_rows.append((resseq, norm_ic, norm_rn))
        normalized[chain_id] = chain_rows
    return normalized


def apply_explicit_residue_identities(ref_structure, mobile_structure, residue_identities):
    """Remap 1-based predicted residues onto verified producer author identities.

    Validates every mapped chain and every residue name/position against both the
    reference and predicted structures before mutating mobile residue IDs. Never
    performs blind positional fallback.
    """
    normalized = validate_residue_identities_schema(residue_identities)
    ref_models = list(ref_structure.get_models())
    mobile_models = list(mobile_structure.get_models())
    if len(ref_models) != 1 or len(mobile_models) != 1:
        raise ValueError('Ambiguous model instances for explicit residue identities')
    ref_chains = {c.id: c for c in ref_models[0].get_chains()}
    mobile_chains = {c.id: c for c in mobile_models[0].get_chains()}

    plan = []
    for chain_id, declared in normalized.items():
        if chain_id not in ref_chains or chain_id not in mobile_chains:
            raise ValueError(f'Explicit residue_identities chain {chain_id!r} missing from structures')
        ref_chain = ref_chains[chain_id]
        mobile_chain = mobile_chains[chain_id]
        ref_by_key = {
            (int(res.id[1]), str(res.id[2]).strip()): res.resname.strip().upper()
            for res in ref_chain
            if res.id[0] == ' ' and 'CA' in res
        }
        mobile_ca = [res for res in mobile_chain if res.id[0] == ' ' and 'CA' in res]
        if len(mobile_ca) != len(declared):
            raise ValueError(
                f'Explicit residue_identities length mismatch on chain {chain_id}: '
                f'mobile={len(mobile_ca)} declared={len(declared)}'
            )
        observed_full = [
            (int(res.id[1]), str(res.id[2]).strip(), res.resname.strip().upper())
            for res in mobile_ca
        ]
        if observed_full == declared:
            for resseq, icode, resname in declared:
                if ref_by_key.get((resseq, icode)) != resname:
                    raise ValueError(
                        f'Reference residue identity mismatch on chain {chain_id} at {resseq}{icode}: '
                        f'expected {resname}, observed {ref_by_key.get((resseq, icode))}'
                    )
            continue
        observed_keys = [(int(res.id[1]), str(res.id[2]).strip()) for res in mobile_ca]
        expected_one_based = [(idx, '') for idx in range(1, len(declared) + 1)]
        if observed_keys != expected_one_based:
            raise ValueError(
                f'Mobile chain {chain_id} is neither exact author numbering nor 1-based sequence numbering'
            )
        new_ids = {}
        for mobile_res, (resseq, icode, resname) in zip(mobile_ca, declared):
            mobile_rn = mobile_res.resname.strip().upper()
            if mobile_rn != resname:
                raise ValueError(
                    f'Predicted residue name mismatch on chain {chain_id} pos {mobile_res.id[1]}: '
                    f'expected {resname}, observed {mobile_rn}'
                )
            if ref_by_key.get((resseq, icode)) != resname:
                raise ValueError(
                    f'Reference residue identity mismatch on chain {chain_id} at {resseq}{icode}: '
                    f'expected {resname}, observed {ref_by_key.get((resseq, icode))}'
                )
            new_ids[id(mobile_res)] = (mobile_res.id[0], resseq, icode if icode else ' ')
        plan.append((mobile_chain, new_ids))

    changed = False
    for mobile_chain, new_ids in plan:
        all_res = list(mobile_chain.get_residues())
        for res in all_res:
            mobile_chain.detach_child(res.id)
        for res in all_res:
            target_id = new_ids.get(id(res))
            if target_id is not None and res.id != target_id:
                res.id = target_id
                changed = True
            mobile_chain.add(res)
    return changed
