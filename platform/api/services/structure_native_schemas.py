'''Discovery for distinct native structure dialects; not a submission gate.

The native preparation owners retain numerical and validation authority.
'''


def _object(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def _array(items):
    return {'type': 'array', 'items': items}


def _opendde_parameter_schema():
    string = {'type': 'string', 'minLength': 1}
    raw_string = {'type': 'string'}
    number = {'type': 'number'}
    boolean = {'type': 'boolean'}
    one = {'type': 'integer', 'minimum': 1}
    ids = {'oneOf': [string, _array(string)]}
    ccd = {'type': 'string', 'pattern': '^CCD_.+'}
    atom_ref = {'oneOf': [string, one]}

    protein_mod = _object({'ptmPosition': one, 'ptmType': ccd}, ('ptmPosition', 'ptmType'))
    base_mod = _object({'basePosition': one, 'modificationType': ccd}, ('basePosition', 'modificationType'))
    legacy_msa = _object({'precomputed_msa_dir': string}, ('precomputed_msa_dir',))
    component = {
        'type': {'enum': ['protein', 'peptide', 'dna', 'rna', 'ligand', 'ion']},
        'id': ids, 'copy_ids': _array(string), 'count': one, 'name': raw_string,
        'sequence': string, 'smiles': string, 'ccd': string, 'ligand_file': string,
        'ion': string, 'element': string,
        'modifications': {'oneOf': [_array(protein_mod), _array(base_mod)]},
        'unpairedMsa': raw_string, 'pairedMsa': raw_string,
        'unpairedMsaPath': string, 'pairedMsaPath': string, 'msa': legacy_msa,
    }

    bond = {
        'left_entity': one, 'entity1': one,
        'right_entity': one, 'entity2': one,
        'left_position': one, 'position1': one,
        'right_position': one, 'position2': one,
        'left_atom': atom_ref, 'atom1': atom_ref,
        'right_atom': atom_ref, 'atom2': atom_ref,
        'left_copy': one, 'copy1': one,
        'right_copy': one, 'copy2': one,
    }

    dist_selector = _object({
        'entity': one,
        'copy': one,
        'positions': {'type': 'array', 'items': one, 'minItems': 1},
    }, ('entity',))
    dist_pair = _object({
        'left': {'type': 'array', 'items': dist_selector, 'minItems': 1},
        'right': {'type': 'array', 'items': dist_selector, 'minItems': 1},
        'min_distance': {'type': 'number', 'minimum': 0.0, 'maximum': 32.0},
        'max_distance': {'type': 'number', 'exclusiveMinimum': 0.0, 'maximum': 32.0},
    }, ('left', 'right', 'max_distance'))
    dist_site = _object({
        'source': {'type': 'array', 'items': dist_selector, 'minItems': 1},
        'site': {'type': 'array', 'items': dist_selector, 'minItems': 1},
        'max_distance': {'type': 'number', 'exclusiveMinimum': 0.0, 'maximum': 32.0},
    }, ('source', 'site', 'max_distance'))
    distance_constraint = _object({
        'pair': _array(dist_pair),
        'site': _array(dist_site),
    })

    tfg_contact = _object({
        'left_entity': one, 'entity1': one,
        'right_entity': one, 'entity2': one,
        'left_position': one, 'position1': one,
        'right_position': one, 'position2': one,
        'left_copy': one, 'copy1': one,
        'right_copy': one, 'copy2': one,
        'left_atom': atom_ref, 'atom1': atom_ref,
        'right_atom': atom_ref, 'atom2': atom_ref,
        'min_distance': {'type': 'number', 'minimum': 0.0},
        'max_distance': {'type': 'number', 'exclusiveMinimum': 0.0},
    })
    tfg_epitope_res = _object({
        'entity': one, 'copy': one, 'position': one, 'residue': string,
    }, ('entity', 'copy', 'position'))
    tfg_window = {'type': 'array', 'items': one, 'minItems': 2, 'maxItems': 2}
    tfg_paratope = {'oneOf': [
        {'enum': ['all', 'cdr']},
        _object({'windows': {'type': 'object', 'minProperties': 1, 'additionalProperties': {'type': 'array', 'items': tfg_window, 'minItems': 1}}}, ('windows',)),
    ]}
    tfg_epitope = _object({
        'residues': {'type': 'array', 'items': tfg_epitope_res, 'minItems': 1},
        'min_fraction': {'type': 'number', 'exclusiveMinimum': 0.0, 'maximum': 1.0},
        'paratope': tfg_paratope,
    }, ('residues',))
    tfg_constraint = _object({
        'movable_chains': {'type': 'array', 'items': string, 'minItems': 1, 'uniqueItems': True},
        'contact': _array(tfg_contact),
        'epitope': tfg_epitope,
    })

    fields = {
        'complex_components': _array(_object(component)),
        'covalent_bonds': _array(_object(bond)),
        'distance_constraint': distance_constraint,
        'constraint': tfg_constraint,
        'opendde_checkpoint': {'enum': ['opendde_v2', 'opendde_v2_co']},
        'opendde_use_msa': boolean,
        'opendde_msa_backend': {'enum': ['auto', 'colabfold_api', 'neurosnap_api', 'none']},
        'opendde_seeds': {'oneOf': [string, _array({'type': 'integer', 'minimum': 0})]},
        'opendde_n_sample': {'type': 'integer', 'minimum': 1, 'maximum': 32},
        'opendde_n_step': {'type': 'integer', 'minimum': 1, 'maximum': 1000},
        'opendde_n_cycle': {'type': 'integer', 'minimum': 1, 'maximum': 20},
        'opendde_dtype': {'enum': ['bf16', 'fp32']},
        'opendde_enable_cache': boolean,
        'opendde_enable_fusion': boolean,
        'opendde_enable_tf32': boolean,
        'opendde_deterministic': boolean,
        'opendde_kernel_mode': {'enum': ['auto', '1', '0']},
        'opendde_low_memory': boolean,
        'opendde_numeric_mode': {'enum': ['default', 'compat']},
        'opendde_triatt_kernel': {'enum': ['auto', 'cuequivariance', 'torch']},
        'opendde_trimul_kernel': {'enum': ['auto', 'cuequivariance', 'torch']},
        'opendde_use_tfg_guidance': boolean,
        'opendde_tfg_rigid': _array(string),
        'opendde_need_atom_confidence': boolean,
        'opendde_cp_size': {'type': 'integer', 'minimum': 1, 'maximum': 8},
    }
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        'title': 'opendde native molecular settings',
        'schema_name': 'opendde_native_structure',
        'schema_version': 1,
        'type': 'object',
        'properties': fields,
        'description': 'OpenDDE v2 native chemistry, distance_constraint (<=32 A), TFG constraint, and v2-only sampling/runtime/kernel/CP settings.',
    }


def parameter_schema(model_id):
    '''Expose model-native chemistry alongside the model scalar catalog.'''
    if model_id == 'opendde':
        return _opendde_parameter_schema()
    string = {'type': 'string'}
    number = {'type': 'number'}
    boolean = {'type': 'boolean'}
    zero = {'type': 'integer', 'minimum': 0}
    one = {'type': 'integer', 'minimum': 1}
    ids = {'oneOf': [string, _array(string)]}
    boltz = model_id == 'boltz2'
    modification = _object({'position': one if boltz else zero, 'ccd': string}, ('position', 'ccd'))
    component = {
        'type': {'enum': ['protein', 'peptide', 'dna', 'rna', 'ligand', 'ion']},
        'id': ids, 'copy_ids': _array(string), 'count': one, 'name': string,
        'sequence': string, 'smiles': string, 'ccd': ids,
        'modifications': _array(modification), 'msa_path': string,
    }
    if boltz:
        component.update(cyclic=boolean, msa=string)
        atom = {'type': 'array', 'prefixItems': [string, one, string], 'minItems': 3, 'maxItems': 3}
        token = {'type': 'array', 'prefixItems': [string, {'oneOf': [one, string]}], 'minItems': 2, 'maxItems': 2}
        constraints = _array({'oneOf': [
            _object({'bond': _object({'atom1': atom, 'atom2': atom}, ('atom1', 'atom2'))}, ('bond',)),
            _object({'contact': _object({'token1': token, 'token2': token, 'max_distance': number, 'force': boolean}, ('token1', 'token2', 'max_distance'))}, ('contact',)),
            _object({'pocket': _object({'binder': string, 'contacts': _array(token), 'max_distance': number, 'force': boolean}, ('binder', 'contacts'))}, ('pocket',)),
        ]})
        fields = {
            'constraints': constraints,
            'properties': _array(_object({'affinity': _object({'binder': string}, ('binder',))}, ('affinity',))),
            'templates': _array(_object({'cif': string, 'pdb': string, 'chain_id': ids, 'template_id': ids, 'force': boolean, 'threshold': number})),
            'boltz_seed': {'type': ['integer', 'null'], 'minimum': 0},
        }
    else:
        component.update(msa={'oneOf': [{'type': 'null'}, _object({'sequences': _array(string)}, ('sequences',))]},
                         msa_format={'enum': ['auto', 'a3m', 'stockholm']},
                         msa_max_sequences={'type': ['integer', 'null'], 'minimum': 1},
                         msa_remove_insertions=boolean)
        bond = {key: string if key.startswith('chain') else zero for key in
                ('chain_id1', 'res_idx1', 'atom_idx1', 'chain_id2', 'res_idx2', 'atom_idx2')}
        fields = {
            'covalent_bonds': _array(_object(bond, tuple(bond))),
            'distogram_conditioning': _array(_object({'chain_id': string, 'distogram': _array(_array(number))}, ('chain_id', 'distogram'))),
        }
    fields['complex_components'] = _array(_object(component))
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
            'title': model_id + ' native molecular settings', 'schema_version': 1,
            'type': 'object', 'properties': fields,
            'description': 'Chemistry subset; scalar settings remain in the model parameter catalog. Native validation remains with this model.'}
