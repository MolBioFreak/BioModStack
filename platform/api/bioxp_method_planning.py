"""Logical occurrence preparation before physical child lowering."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from bioxp_method_liquids import resolve_liquid_settings, record_liquid_application
from bioxp_method_simulation import channel_wells, plan_tip_policy

# Paths are application requests, not guessed Cavro opcodes.
RECIPE_FIELDS = {
    'selected_correction': ('selected_correction',),
    'target_volume_ul': ('target_liquid_ul',),
    'commanded_corrected_aspiration_ul': ('commanded_aspiration_ul',),
    'aspirate_speed_ul_s': ('aspiration_speed_ul_s',),
    'aspiration_top_speed_ul_s': ('aspiration_speed_ul_s',),
    'aspiration_delay_ms': ('aspiration_delay_ms',),
    'dispense_delay_ms': ('dispense_delay_ms',),
    'dispense_segments': ('dispense_segments',),
    'blowout_leading_air_gap_ul': ('leading_air', 'volume_ul'),
    'carry_trailing_air_gap_ul': ('trailing_air', 'volume_ul'),
    'number_of_dispenses': ('multi', 'sample_count'),
    'dispense_volume_ul': ('multi', 'sample_volume_ul'),
    'conditioning_volume_ul': ('multi', 'conditioning_volume_ul'),
    'number_back_to_source': ('multi', 'conditioning_back_to_source_count'),
    'excess_volume_ul': ('multi', 'excess_volume_ul'),
    'reaspiration_volume_ul': ('multi', 'reaspiration', 'volume_ul'),
    'dispense_to_reaspiration_delay_ms': ('multi', 'dispense_to_reaspiration_delay_ms'),
}
# One class value, the speed of aspirating air gaps, lands on each existing
# native Air phase (Recipe.leading_air/trailing_air.speed_ul_s). No phase is
# created for it; an explicitly null/absent phase receives nothing.
AIR_GAP_SPEED_FIELD = 'air_gap_aspiration_speed_ul_s'
AIR_GAP_SPEED_PATHS = (('leading_air', 'speed_ul_s'), ('trailing_air', 'speed_ul_s'))
# Retained explicit representation errors:
# A legacy distance/speed alone supplies no calibrated reference or scale.
# SurfaceMove owns explicit metric/native geometry; class labels do not.
# Legacy calibration_function/correction_points are not an explicit selection.
# selected_correction is pinned and evaluated exactly once by native Recipe.
UNMAPPED_REASONS = {
    'retract_distance_mm': 'A class distance alone defines no Z mm-to-steps conversion; author surface_move with explicit reference, scale and speed',
    'calibration_function': 'Legacy unpinned function is documentary; explicitly select selected_correction with calibration_id, revision, context and function',
    'correction_points': 'Legacy unpinned points are documentary; explicitly select selected_correction with calibration_id, revision, context and function',
}


def liquid_field_matrix():
    """Discovery of application boundaries; source fields are never silently aliases."""
    from bioxp_method_liquids import FIELDS, starter_entries
    from bioxp_method_native import SETTINGS, EXPORT
    reasons = {
        **UNMAPPED_REASONS,
        'dispense_top_speed_ul_s': 'Native dispense speed belongs to each ordered segment; no single speed replaces segmented/multi speeds.',
        'dispense_speed_ul_s': 'Native dispense speed belongs to each ordered segment; no segment volume/order is inferred.',
        'final_empty_tip': 'Boolean does not specify native final_empty_speed_ul_s or final_empty_before; single-dispense air-gap transfers default final_empty_speed_ul_s to the final dispense segment speed unless explicitly set (or null/0 to disable).',
        'excess_destination': 'Native multi.excess requires explicit ordered positioning and segments; a destination label cannot supply these.',
        'separate_carry_dispense_speed_ul_s': 'Recipe has no separate carry-air dispense phase; explicit segments/motions stay native-owned.',
        'separate_blowout_dispense_speed_ul_s': 'Recipe has no separate blowout-air dispense phase; final empty requires its explicit native speed.',
        'immersion_depth_mm': 'Author a surface_move metric displacement with explicit reference and calibration scale; a class depth alone cannot supply those operands.',
        'retract_speed_mm_s': 'Author surface_move with explicit metric speed calibration or native speed; no apparatus scale is inferred from the class.',
        'search_speed_mm_s': 'Native fluid search uses explicit pressure/search parameters, not an inferred mm/s conversion.',
        'tracking': 'Legacy flag does not supply a trajectory; author Recipe.aspiration_tracking or a typed tracked_aspirate instruction with explicit surface reference and motion parameters.',
        'touch_off': 'Requires explicit native positioning; contact coordinates and sequence are not inferred.',
        'lld': 'Native plld requires explicit pressure/search parameters; a class flag cannot supply them.',
        'contact_mode': 'Documentary contact intent; no native contact classification or positioning is inferred.',
        'channels': 'Authored on Recipe.channels; class inheritance cannot choose physical channels.',
        'head_reference': 'Authored positioning belongs to native phase instructions; no geometry is inferred.',
        'tip_profile_id': 'Source identity is not native loaded-tip selection, calibration or pickup.',
        'tip_policy': 'Method tip_policy owner is independent of class inheritance.',
    }
    rows = []
    inventory = FIELDS | set(SETTINGS['properties']) | {key for entry in starter_entries() for key in entry['settings']}
    for field in sorted(inventory):
        paths, phase = [], None
        if field in RECIPE_FIELDS:
            paths = ['/recipe/' + '/'.join(RECIPE_FIELDS[field])]
        elif field == AIR_GAP_SPEED_FIELD:
            paths = ['/recipe/' + '/'.join(path) for path in AIR_GAP_SPEED_PATHS]
            phase = 'existing non-null air phases only'
        elif field in SETTINGS['properties']:
            paths = ['/recipe/phase_settings/{explicit_phase}/' + field]
            phase = 'explicit setting_phases selection required'
        elif field in {'slope_n1', 'slope_n2'}:
            paths = ['/recipe/phase_settings/{explicit_phase}/slope/' + ('0' if field == 'slope_n1' else '1')]
            phase = 'both source slopes and identical explicit setting_phases required'
        units = next((unit for suffix, unit in (('_ul_s', 'uL/s'), ('_mm_s', 'mm/s'), ('_ul', 'uL'), ('_ms', 'ms'), ('_mm', 'mm')) if field.endswith(suffix)), None)
        rows.append({'field': field, 'native_paths': paths, 'units': units, 'phase': phase,
            'status': 'mapped' if paths else 'not_mapped',
            'boundary': 'Existing native Recipe/Application semantics; no inferred phase or physical application.' if paths else reasons.get(field, 'No equivalent native Recipe field is published.'),
            'requested': 'raw presence retained', 'resolved': 'requested, authored class, matching source, exact Water',
            'emitted': 'actual normalized payload only', 'applied': 'unknown until reported',
            'source_revision': EXPORT['source_commit']})
    return rows


def liquid_selection_schema():
    """Typed executable selection fields; persistence still preserves raw JSON."""
    from bioxp_method_native import SETTINGS
    number = {'anyOf': [{'type': 'number'}, {'type': 'string'}, {'type': 'null'}]}
    settings = {key: deepcopy(number) for key in (*RECIPE_FIELDS, AIR_GAP_SPEED_FIELD) if key != 'dispense_segments'}
    from bioxp_method_native import EXPORT
    from bioxp_method_calibration import inline_schema
    settings['selected_correction'] = inline_schema(EXPORT['recipe']['properties']['selected_correction'], EXPORT['recipe'])
    settings.update({key: {'anyOf': [deepcopy(value), {'type': 'null'}]} for key, value in SETTINGS['properties'].items()})
    settings.update({key: deepcopy(number) for key in ('slope_n1', 'slope_n2')})
    settings['dispense_segments'] = {'type': 'array', 'items': {'type': 'object', 'properties': {
        'volume_ul': deepcopy(number), 'speed_ul_s': deepcopy(number),
        'source_heading': {'type': 'string'}, 'evidence': {'type': 'string'}}, 'required': ['volume_ul', 'speed_ul_s']}}
    context = {'type': 'object', 'properties': {
        'generation': {'type': 'string'}, 'tip_profile_id': {'type': 'string'}, 'filter_type': {'type': 'string'},
        'mode': {'enum': ['single-dispense', 'multi-dispense']}, 'recipe_context': {'type': 'string'},
        'target_volume_ul': deepcopy(number), 'aliquot_volume_ul': deepcopy(number), 'sample_count': {'type': 'integer'},
        'applicable_fields': {'type': 'array', 'items': {'type': 'string'}}}}
    entry = {'type': 'object', 'properties': {'id': {'type': 'string'}, 'revision': {'type': 'integer'},
        'context': deepcopy(context), 'settings': {'type': 'object', 'properties': deepcopy(settings)},
        'authored_settings': {'type': 'object', 'additionalProperties': True,
            'description': 'Only explicitly edited fields; presence including null is authored. Update with settings atomically.'},
        'provenance_kind': {'type': 'string'}}, 'required': ['id', 'revision', 'context', 'settings']}
    return {'type': 'object', 'additionalProperties': False, 'required': ['context'], 'properties': {
        'requested': {'type': 'object', 'properties': settings}, 'context': context,
        'water': {'anyOf': [{'type': 'string'}, deepcopy(entry), {'type': 'null'}]},
        'liquid_class': {'anyOf': [{'type': 'string'}, deepcopy(entry), {'type': 'null'}]},
        'setting_phases': {'type': 'object', 'properties': {key: {'enum': ['leading_air', 'aspirate', 'trailing_air', 'dispense']}
            for key in (*SETTINGS['properties'], 'slope_n1', 'slope_n2')}, 'additionalProperties': False}}}


def same_setting(left, right):
    if isinstance(left, bool) or isinstance(right, bool) or left is None or right is None:
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(same_setting(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(same_setting(a, b) for a, b in zip(left, right))
    if left == right:
        return True
    try:
        a, b = Decimal(str(left)), Decimal(str(right))
        return a.is_finite() and b.is_finite() and a == b
    except ArithmeticError:
        return False


def liquid_resolution(inputs, dependencies):
    selection = inputs.pop('liquid', None)
    if selection is None:
        return None
    if not isinstance(selection, dict) or set(selection) - {'requested', 'context', 'water', 'liquid_class', 'setting_phases'}:
        raise ValueError('Unknown liquid selection fields; no scientific setting is silently discarded')
    def entry(name):
        value = selection.get(name)
        if isinstance(value, str):
            entries = dependencies.get('liquid_classes', [])
            matches = [x for x in entries if x.get('id') == value]
            if len(matches) != 1:
                raise ValueError(f'Liquid dependency {value!r} must identify one pinned entry')
            return matches[0]
        if value is not None and not isinstance(value, dict):
            raise ValueError(f'{name}: expected an embedded entry or pinned ID')
        return value
    recipe = inputs.get('recipe')
    if not isinstance(recipe, dict):
        raise ValueError('Liquid-class application requires an explicit native recipe')
    requested = deepcopy(selection.get('requested', {}))
    if not isinstance(requested, dict) or not isinstance(selection.get('context'), dict):
        raise ValueError('Liquid requested settings and context must be objects')
    recipe_requested = {}
    for field, path in RECIPE_FIELDS.items():
        value = recipe
        for key in path:
            if not isinstance(value, dict) or key not in value:
                break
            value = value[key]
        else:
            recipe_requested[field] = deepcopy(value)
            if field not in requested:
                requested[field] = deepcopy(value)
    # Authored air-phase speeds count as the request only when every authored
    # phase agrees; differing phase speeds stay phase-specific authored values.
    # A phase missing its speed is not filled from the other phase's speed.
    phases = [recipe[p] for p, _ in AIR_GAP_SPEED_PATHS if isinstance(recipe.get(p), dict)]
    authored_air = [phase['speed_ul_s'] for phase in phases if 'speed_ul_s' in phase]
    if authored_air and len(authored_air) == len(phases) and all(same_setting(authored_air[0], v) for v in authored_air):
        recipe_requested[AIR_GAP_SPEED_FIELD] = deepcopy(authored_air[0])
        if AIR_GAP_SPEED_FIELD not in requested:
            requested[AIR_GAP_SPEED_FIELD] = deepcopy(authored_air[0])
    for field, phase in selection.get('setting_phases', {}).items():
        values = (recipe.get('phase_settings') or {}).get(phase, {})
        if field in values and field not in requested:
            requested[field] = deepcopy(values[field])
            recipe_requested[field] = deepcopy(values[field])
    resolution = resolve_liquid_settings(requested,
        liquid_class=entry('liquid_class'), water=entry('water'), context=selection['context'])
    actual_context = {'mode': {'single': 'single-dispense', 'multi': 'multi-dispense'}.get(recipe.get('mode'))}
    if recipe.get('mode') == 'multi':
        multi = recipe.get('multi') or {}
        actual_context.update(aliquot_volume_ul=multi.get('sample_volume_ul'), sample_count=multi.get('sample_count'))
    else:
        actual_context['target_volume_ul'] = recipe.get('target_liquid_ul')
    for owner, declared in [('context', selection['context'])] + [
            (name, value.get('context', {})) for name in ('water', 'liquid_class') if (value := entry(name))]:
        for key, actual in actual_context.items():
            if key in declared and actual is not None and not same_setting(declared[key], actual):
                resolution['issues'].append({'code': 'liquid_recipe_context_discrepancy', 'category': 'advisory',
                    'path': '/' + owner + '/' + key, 'declared': deepcopy(declared[key]), 'actual': deepcopy(actual),
                    'message': 'Declared context differs from authored recipe; fallback and native intent are unchanged.'})
    resolution['selection_requested'] = deepcopy(selection.get('requested', {}))
    resolution['recipe_requested_fields'] = recipe_requested
    emitted = {}
    for field, value in resolution['resolved'].items():
        path = RECIPE_FIELDS.get(field)
        phase = selection.get('setting_phases', {}).get(field)
        if field in {'slope_n1', 'slope_n2'} and phase is not None:
            fields = ('slope_n1', 'slope_n2')
            if phase not in {'leading_air', 'aspirate', 'trailing_air', 'dispense'} or any(
                    f not in resolution['resolved'] or selection.get('setting_phases', {}).get(f) != phase for f in fields):
                raise ValueError('Source slope_n1/n2 require both values and the same explicit native setting phase')
            pair = [deepcopy(resolution['resolved'][f]) for f in fields]
            target = recipe.setdefault('phase_settings', {}).setdefault(phase, {})
            if 'slope' in target and not same_setting(target['slope'], pair):
                raise ValueError('Source slopes conflict with explicitly authored phase slope')
            target['slope'] = pair
            emitted[field] = {'status': 'emitted', 'value': deepcopy(value),
                              'native_path': '/recipe/phase_settings/' + phase + '/slope/' + str(fields.index(field))}
            continue
        if phase is not None:
            from bioxp_method_native import SETTINGS
            if phase not in {'leading_air', 'aspirate', 'trailing_air', 'dispense'} or field not in SETTINGS['properties']:
                raise ValueError(f'{field}: unsupported explicit setting phase {phase!r}')
            path = ('phase_settings', phase, field)
        if path is None and field == AIR_GAP_SPEED_FIELD:
            continue  # applied after every phase volume is placed, below
        if path is None:
            resolution['issues'].append({'code': 'liquid_field_not_mapped', 'category': 'advisory',
                'path': '/' + field, 'message': 'No native recipe field mapping; retained, not reported applied.'})
            if resolution['fields'][field]['requested']['present']:
                reason = UNMAPPED_REASONS.get(field)
                raise ValueError(f'{field}: explicit liquid setting has no native recipe mapping; no partial recipe emitted'
                                 + (f' ({reason})' if reason else ''))
            continue
        applied_value = deepcopy(value)
        if field == 'dispense_segments':
            applied_value = []
            for segment in value:
                if segment.get('evidence') == 'source_dash_no_first_segment_reported' and segment.get('volume_ul') is None and segment.get('speed_ul_s') is None:
                    continue  # source explicitly reports no first segment; retained in resolved ledger
                if segment.get('volume_ul') is None or segment.get('speed_ul_s') is None:
                    raise ValueError('Incomplete dispense segment; no fabricated volume/speed')
                applied_value.append({key: segment[key] for key in ('volume_ul', 'speed_ul_s')})
        target = recipe
        for key in path[:-1]:
            if key not in target:
                target[key] = {}
            if not isinstance(target[key], dict):
                raise ValueError(f'{field}: explicit null/incompatible recipe phase is not overwritten by Water')
            target = target[key]
        key = path[-1]
        if key in target and not same_setting(target[key], applied_value):
            # Do not overwrite a separately authored recipe value.
            raise ValueError(f'{field}: liquid setting conflicts with explicitly authored recipe {"/".join(path)}')
        target[key] = deepcopy(applied_value)
        emitted[field] = {'status': 'emitted', 'value': deepcopy(applied_value), 'native_path': '/recipe/' + '/'.join(path)}
    if AIR_GAP_SPEED_FIELD in resolution['resolved'] and AIR_GAP_SPEED_FIELD not in selection.get('setting_phases', {}):
        value = resolution['resolved'][AIR_GAP_SPEED_FIELD]
        explicit = resolution['fields'][AIR_GAP_SPEED_FIELD]['requested']['present']
        paths, retained = [], []
        for phase, key in AIR_GAP_SPEED_PATHS:
            target = recipe.get(phase)
            if not isinstance(target, dict):
                continue  # absent/explicit-null air phase: no air stroke, nothing fabricated
            if key in target and not same_setting(target[key], value):
                if explicit:
                    raise ValueError(f'{AIR_GAP_SPEED_FIELD}: liquid setting conflicts with explicitly authored recipe {phase}/{key}')
                retained.append('/recipe/' + phase + '/' + key)  # authored phase speed is never overwritten
                continue
            target[key] = deepcopy(value)
            paths.append('/recipe/' + phase + '/' + key)
        if paths:
            emitted[AIR_GAP_SPEED_FIELD] = {'status': 'emitted', 'value': deepcopy(value), 'native_paths': paths,
                                            'native_path': paths[0], 'authored_phase_values_retained': retained}
        elif explicit:
            raise ValueError(f'{AIR_GAP_SPEED_FIELD}: recipe has no leading_air/trailing_air phase to receive the explicit speed; no air phase is fabricated')
        else:
            resolution['issues'].append({'code': 'liquid_field_not_emitted', 'category': 'advisory', 'path': '/' + AIR_GAP_SPEED_FIELD,
                'message': 'No receiving native air phase (or authored phase speeds retained); not reported applied.'})
    # Native compile_liquid_recipe emits air-phase settings only inside the
    # corresponding non-null Air branch. Retain the authored setting payload,
    # but do not call it emitted when that branch produces no operation.
    for field, emission in emitted.items():
        path = emission.get('native_path', '').split('/')
        if len(path) > 3 and path[2] == 'phase_settings' and path[3] in ('leading_air', 'trailing_air') and recipe.get(path[3]) is None:
            emission.update(status='not_emitted', reason='receiving_air_phase_absent')
            resolution['issues'].append({'code': 'liquid_field_not_emitted', 'category': 'advisory',
                'path': '/' + field, 'message': 'Native recipe omits settings for the absent air phase; no air stroke is added.'})
    resolution = record_liquid_application(resolution, emitted=emitted)
    recipe.setdefault('liquid_settings', {})['bms_resolution'] = deepcopy(resolution)
    return resolution


def _dec(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _plain(value):
    text = format(value.normalize(), 'f')
    return text


def _resolve_liquid_entry(selection, name, dependencies=None):
    """Resolve an embedded liquid-class dict or a pinned string ID from dependencies."""
    value = selection.get(name) if isinstance(selection, dict) else None
    if isinstance(value, str):
        entries = (dependencies or {}).get('liquid_classes', [])
        matches = [x for x in entries if isinstance(x, dict) and x.get('id') == value]
        if len(matches) == 1:
            return matches[0]
        return None
    return value if isinstance(value, dict) else None


def conditioned_single(inputs, dependencies=None):
    """A single transfer whose class (or request) carries a conditioning volume.

    Native Recipe holds conditioning only in its multi block, so such a transfer
    runs as one aliquot with the conditioning returned to the source first
    (Tecan 399156 p6: the 1 uL contact dispense includes 4.575 uL conditioning).
    """
    recipe, liquid = inputs.get('recipe'), inputs.get('liquid')
    if not isinstance(recipe, dict) or not isinstance(liquid, dict) or recipe.get('mode', 'single') != 'single':
        return False
    requested = liquid.get('requested') if isinstance(liquid.get('requested'), dict) else {}
    cls = _resolve_liquid_entry(liquid, 'liquid_class', dependencies) or {}
    explicit = 'conditioning_volume_ul' in requested
    amount = _dec(requested.get('conditioning_volume_ul', (cls.get('settings') or {}).get('conditioning_volume_ul')))
    if amount is None or amount < 0 or (amount == 0 and not explicit):
        return False  # an explicit 0 still needs the receiving block so the class value is replaced
    # Receiving multi block; the class conditioning volume lands in it via RECIPE_FIELDS.
    recipe['multi'] = {'sample_count': 1, 'conditioning_before': [], 'conditioning_after': [],
                       'excess_volume_ul': 0, 'excess': None, 'reaspiration': None,
                       'dispense_to_reaspiration_delay_ms': None, 'aliquots': []}
    return True


def apply_conditioning(recipe, volume):
    """Finish a conditioned single transfer as a native one-aliquot multi recipe."""
    multi = recipe['multi']
    conditioning = _dec(multi.get('conditioning_volume_ul'))
    sample = _dec(volume)
    if conditioning is None or sample is None:
        raise ValueError('Conditioned transfer needs a volume and a conditioning volume')
    segments = recipe.get('dispense_segments') or []
    if not segments:
        raise ValueError('This transfer still needs dispense segments (volume and speed); set it in the step\'s advanced recipe fields.')
    multi.setdefault('conditioning_back_to_source_count', 1 if conditioning > 0 else 0)
    multi.setdefault('conditioning_speed_ul_s', deepcopy(segments[0]['speed_ul_s']))
    multi['sample_volume_ul'] = deepcopy(volume)
    multi['aliquots'] = [{'before': [], 'segments': deepcopy(segments), 'after': []}]
    recipe['mode'] = 'multi'
    recipe['dispense_segments'] = []
    # Aspirated liquid = sample + conditioning; commanded displacement adds the
    # conditioning on top of the class's corrected sample volume.
    returned = conditioning * Decimal(multi['conditioning_back_to_source_count'])
    recipe['target_liquid_ul'] = _plain(sample + returned)
    commanded = _dec(recipe.get('commanded_aspiration_ul'))
    if commanded is not None:
        recipe['commanded_aspiration_ul'] = _plain(commanded + returned)
    recipe.setdefault('liquid_settings', {})['conditioning_default'] = {
        'conditioning_ul': _plain(conditioning), 'returns_to_source': multi['conditioning_back_to_source_count'],
        'basis': 'single transfer run as one native aliquot after conditioning back to source (Tecan 399156 p6 1 uL contact method); editable'}


def scale_class_volume(recipe, volume, class_target):
    """A class measured at a different volume: scale its corrected aspiration and dispense segments.

    The class ratio (corrected / target) is kept, e.g. 1.175/1 for 0.5 uL gives
    0.5875 uL. Only class-supplied values are scaled; the record says so.
    For 2-segment starters, the final fast tail segment is preserved whenever
    scaled > last_vol (setting first_vol = scaled - last_vol), and collapsed to
    a single segment at the final speed when scaled <= last_vol.
    """
    resolution = (recipe.get('liquid_settings') or {}).get('bms_resolution') or {}
    fields = resolution.get('fields') or {}
    def from_class(field):
        record = fields.get(field) or {}
        return not (record.get('requested') or {}).get('present')
    target = _dec(volume)
    measured = _dec(class_target)
    corrected = _dec(recipe.get('commanded_aspiration_ul'))
    if (None in (target, measured, corrected) or target <= 0 or measured <= 0
            or target == measured or not from_class('commanded_corrected_aspiration_ul')):
        return
    ratio = corrected / measured
    scaled = (target * ratio).quantize(Decimal('0.0001'))
    if scaled <= 0:
        return
    recipe['commanded_aspiration_ul'] = _plain(scaled)
    segments = recipe.get('dispense_segments') or []
    if segments and from_class('dispense_segments'):
        seg_vols = [_dec(seg.get('volume_ul')) for seg in segments if isinstance(seg, dict)]
        if (len(seg_vols) == len(segments)
                and all(v is not None and v > 0 for v in seg_vols)
                and sum(seg_vols, Decimal(0)) == corrected):
            if len(segments) == 1:
                segments[0]['volume_ul'] = _plain(scaled)
            elif len(segments) == 2:
                last_vol = seg_vols[-1]
                if scaled > last_vol:
                    segments[0]['volume_ul'] = _plain(scaled - last_vol)
                    segments[1]['volume_ul'] = _plain(last_vol)
                else:
                    recipe['dispense_segments'] = [
                        {'volume_ul': _plain(scaled), 'speed_ul_s': deepcopy(segments[-1]['speed_ul_s'])}
                    ]
            else:
                last_vol = seg_vols[-1]
                if scaled <= last_vol:
                    recipe['dispense_segments'] = [
                        {'volume_ul': _plain(scaled), 'speed_ul_s': deepcopy(segments[-1]['speed_ul_s'])}
                    ]
                else:
                    scaled_vols = [(v * scaled / corrected).quantize(Decimal('0.0001')) for v in seg_vols[:-1]]
                    remainder = scaled - sum(scaled_vols, Decimal(0))
                    if remainder > 0 and all(v > 0 for v in scaled_vols):
                        for seg, vol in zip(segments[:-1], scaled_vols):
                            seg['volume_ul'] = _plain(vol)
                        segments[-1]['volume_ul'] = _plain(remainder)
                    else:
                        recipe['dispense_segments'] = [
                            {'volume_ul': _plain(scaled), 'speed_ul_s': deepcopy(segments[-1]['speed_ul_s'])}
                        ]
    recipe.setdefault('liquid_settings', {})['volume_scaling'] = {
        'class_target_ul': _plain(measured), 'step_volume_ul': _plain(target), 'ratio': _plain(ratio.quantize(Decimal('0.0001'))),
        'commanded_aspiration_ul': _plain(scaled), 'basis': 'class corrected/target ratio applied to the step volume; editable'}


def default_single_blowout(recipe, *, explicit, conditioned=False):
    """Default Tecan 399156 single-dispense blowout (final_empty_speed_ul_s) when air gaps exist.

    Explicitly authored final_empty_speed_ul_s (including null or 0 to disable)
    is always respected. When omitted on a single-dispense (or conditioned single)
    transfer that aspirates leading/trailing air gaps, default to the final
    dispense segment speed so carry + sample + blowout empty cleanly to plunger 0.
    """
    if explicit:
        raw = recipe.get('final_empty_speed_ul_s')
        if raw is not None and not isinstance(raw, bool) and _dec(raw) == Decimal(0):
            recipe['final_empty_speed_ul_s'] = None
        return
    is_single = recipe.get('mode', 'single') == 'single' or conditioned
    if not is_single:
        recipe.setdefault('final_empty_speed_ul_s', None)
        return
    has_air = any(
        isinstance(recipe.get(phase), dict) and (_dec(recipe[phase].get('volume_ul')) or Decimal(0)) > 0
        for phase in ('leading_air', 'trailing_air')
    )
    if not has_air:
        recipe.setdefault('final_empty_speed_ul_s', None)
        return
    if conditioned:
        aliquots = (recipe.get('multi') or {}).get('aliquots') or []
        segments = (aliquots[-1].get('segments') or []) if aliquots and isinstance(aliquots[-1], dict) else []
    else:
        segments = recipe.get('dispense_segments') or []
    if not segments or not isinstance(segments[-1], dict):
        recipe.setdefault('final_empty_speed_ul_s', None)
        return
    speed = segments[-1].get('speed_ul_s')
    speed_dec = _dec(speed)
    if speed_dec is None or speed_dec <= 0:
        recipe.setdefault('final_empty_speed_ul_s', None)
        return
    recipe['final_empty_speed_ul_s'] = deepcopy(speed)
    recipe.setdefault('liquid_settings', {})['final_empty_default'] = {
        'speed_ul_s': deepcopy(speed),
        'basis': 'default: Tecan 399156 single-dispense blowout at final dispense segment speed to empty leading/trailing air gaps; set final_empty_speed_ul_s to null or 0 to disable',
    }


def validate_single_recipe_volume_conservation(recipe):
    """Reject single-dispense recipes whose dispense segments exceed total aspirated stroke volume."""
    if not isinstance(recipe, dict) or recipe.get('mode') != 'single':
        return
    if recipe.get('commanded_aspiration_ul') is None:
        return  # selected_correction is evaluated once by the native runtime
    aspirated = _dec(recipe.get('commanded_aspiration_ul'))
    if aspirated is None:
        return
    leading_air = recipe.get('leading_air')
    trailing_air = recipe.get('trailing_air')
    leading = _dec(leading_air.get('volume_ul')) if isinstance(leading_air, dict) else Decimal(0)
    trailing = _dec(trailing_air.get('volume_ul')) if isinstance(trailing_air, dict) else Decimal(0)
    if leading is None or trailing is None:
        return
    segments = recipe.get('dispense_segments') or []
    if not isinstance(segments, list) or not segments:
        return
    seg_vols = [_dec(seg.get('volume_ul')) for seg in segments if isinstance(seg, dict)]
    if len(seg_vols) != len(segments) or any(v is None for v in seg_vols):
        return
    dispensed = sum(seg_vols, Decimal(0))
    total_aspirated = aspirated + leading + trailing
    if dispensed > total_aspirated:
        air_total = leading + trailing
        raise ValueError(
            f'Single-dispense segments total {_plain(dispensed)} uL, exceeding total aspirated stroke '
            f'{_plain(total_aspirated)} uL ({_plain(aspirated)} uL commanded aspiration + '
            f'{_plain(air_total)} uL leading/trailing air); plunger would bottom out before completing dispense'
        )


def default_transfer_timeout(recipe):
    """Unset command timeout: twice the expected plunger time plus 1 s, at least 2 s.

    Expected time sums each stroke's volume over its speed (including multi
    aliquots, conditioning returns, excess, and reaspiration) plus aspiration,
    dispense, and dispense-to-reaspiration delays. Stays unset when any needed
    speed is unknown; an authored value wins.
    """
    if 'timeout_ms' in recipe:
        return
    def number(value):
        if isinstance(value, bool):
            return None
        try:
            result = Decimal(str(value))
            return result if result.is_finite() and result > 0 else None
        except (InvalidOperation, ValueError):
            return None
    strokes = [(recipe.get('commanded_aspiration_ul') or recipe.get('target_liquid_ul'), recipe.get('aspiration_speed_ul_s'))]
    strokes += [(phase.get('volume_ul'), phase.get('speed_ul_s')) for phase in (recipe.get('leading_air'), recipe.get('trailing_air')) if isinstance(phase, dict)]
    strokes += [(seg.get('volume_ul'), seg.get('speed_ul_s')) for seg in recipe.get('dispense_segments') or [] if isinstance(seg, dict)]
    multi = recipe.get('multi')
    extra_empty_volume = Decimal(0)
    dispense_delay_count = 1
    reasp_delay_ms = Decimal(0)
    if isinstance(multi, dict):
        cond_vol = number(multi.get('conditioning_volume_ul'))
        raw_cond_count = multi.get('conditioning_back_to_source_count', 1)
        cond_count = raw_cond_count if isinstance(raw_cond_count, int) and not isinstance(raw_cond_count, bool) and raw_cond_count > 0 else 0
        if cond_vol is not None and cond_count > 0:
            strokes.append((cond_vol * Decimal(cond_count), multi.get('conditioning_speed_ul_s')))
        aliquots = [a for a in (multi.get('aliquots') or []) if isinstance(a, dict)]
        for aliquot in aliquots:
            strokes += [(seg.get('volume_ul'), seg.get('speed_ul_s')) for seg in aliquot.get('segments') or [] if isinstance(seg, dict)]
        excess = multi.get('excess')
        if isinstance(excess, dict):
            if 'segments' in excess:
                strokes += [(seg.get('volume_ul'), seg.get('speed_ul_s')) for seg in excess.get('segments') or [] if isinstance(seg, dict)]
            elif 'volume_ul' in excess:
                strokes.append((excess.get('volume_ul'), excess.get('speed_ul_s')))
        else:
            retained_excess = number(multi.get('excess_volume_ul'))
            if retained_excess is not None:
                extra_empty_volume += retained_excess
        raw_sample_count = multi.get('sample_count')
        sample_count = raw_sample_count if isinstance(raw_sample_count, int) and not isinstance(raw_sample_count, bool) and raw_sample_count > 0 else 0
        aliquot_count = len(aliquots) or sample_count
        reasp = multi.get('reaspiration')
        if isinstance(reasp, dict):
            reasp_vol = number(reasp.get('volume_ul'))
            if reasp_vol is not None:
                reasp_total = reasp_vol * Decimal(max(1, aliquot_count))
                strokes.append((reasp_total, reasp.get('speed_ul_s')))
                extra_empty_volume += reasp_total
        reasp_delay = number(multi.get('dispense_to_reaspiration_delay_ms'))
        if reasp_delay is not None:
            reasp_delay_ms = reasp_delay * Decimal(max(1, aliquot_count))
        dispense_delay_count = max(1, aliquot_count + (1 if isinstance(excess, dict) else 0))
    final_empty_speed = number(recipe.get('final_empty_speed_ul_s'))
    if final_empty_speed is not None:
        air_total = sum((number(phase.get('volume_ul')) or Decimal(0) for phase in (recipe.get('leading_air'), recipe.get('trailing_air')) if isinstance(phase, dict)), Decimal(0))
        empty_total = air_total + extra_empty_volume
        if empty_total > 0:
            strokes.append((empty_total, final_empty_speed))
    seconds = Decimal(0)
    for volume, speed in strokes:
        volume, speed = number(volume), number(speed)
        if volume is None or speed is None:
            return
        seconds += volume / speed
    expected_ms = (
        seconds * 1000
        + (number(recipe.get('aspiration_delay_ms')) or 0)
        + (number(recipe.get('dispense_delay_ms')) or 0) * Decimal(dispense_delay_count)
        + reasp_delay_ms
    )
    timeout = max(2000, int((expected_ms * 2 + 1000).to_integral_value(rounding='ROUND_CEILING')))
    recipe['timeout_ms'] = timeout
    recipe.setdefault('liquid_settings', {})['timeout_default'] = {
        'value_ms': timeout, 'expected_ms': format(expected_ms.quantize(Decimal('1')), 'f'),
        'basis': 'default: 2 x expected plunger time + 1 s, minimum 2 s; editable'}


def prepare_class_transfer(inputs):
    """Bind authored transfer quantities; no inferred recipe science or defaults."""
    recipe = inputs.get('recipe')
    if not isinstance(recipe, dict):
        raise ValueError('Class-selected Transfer requires explicit recipe phase options')
    # A multi Transfer's amount is the per-destination sample intent. Its
    # total target/corrected aspiration and conditioning remain authored.
    mode = recipe.get('mode', 'single')
    if 'channels' not in inputs:
        raise ValueError('Transfer has no plunger channels yet; choose them under Plunger channels in the step editor')
    bindings = {'mode': mode, 'channels': inputs['channels']}
    # Structural parts only: no extra positioning hooks, no multi block.
    # Scientific values (speeds, segments, timeout) still come from the class or the author;
    # omitted final_empty_speed_ul_s is resolved after liquid_resolution by default_single_blowout.
    for key in ('before_leading_air', 'before_liquid', 'after_liquid', 'before_dispense', 'after_dispense', 'final_empty_before'):
        recipe.setdefault(key, [])
    if mode != 'multi':
        recipe.setdefault('multi', None)
    if mode == 'multi':
        multi = recipe.get('multi')
        if not isinstance(multi, dict):
            raise ValueError('Multi Transfer requires explicit multi recipe options')
        if 'sample_volume_ul' in multi and not same_setting(multi['sample_volume_ul'], inputs['volume_ul']):
            raise ValueError('Transfer conflicts with recipe sample_volume_ul')
        multi['sample_volume_ul'] = deepcopy(inputs['volume_ul'])
    else:
        bindings['target_liquid_ul'] = inputs['volume_ul']
    for key, value in bindings.items():
        if key in recipe and not same_setting(recipe[key], value):
            raise ValueError(f'Transfer conflicts with recipe {key}')
        recipe[key] = deepcopy(value)
    if 'aspirate_speed' in inputs:
        if 'aspiration_speed_ul_s' in recipe and not same_setting(recipe['aspiration_speed_ul_s'], inputs['aspirate_speed']):
            raise ValueError('Transfer aspiration speed conflicts with recipe')
        recipe['aspiration_speed_ul_s'] = inputs['aspirate_speed']
    if 'dispense_speed' in inputs:
        raise ValueError('Class Transfer uses ordered recipe segment speeds; remove legacy dispense_speed explicitly')


Z_STEPS_PER_MM = Decimal('2015.748')  # robot tip_length.Z_STEPS_PER_MM (51200 / 25.4)
LIQUID_DETECTION_DEFAULTS = {'when': 'first_draw', 'mode': 'by_level', 'expected': True,
    'submerge_mm': '1', 'follow_mm': '0', 'floor_clearance_mm': '1', 'level_tolerance_mm': '0.5',
    'search_speed_native': 300, 'start_mode': 0, 'sensing': 'pressure', 'on_contact_delay_ms': 0,
    'mismatch_response': 'pause', 'mismatch_tolerance_mm': '1', 'mismatch_tolerance_percent': '15'}


def liquid_detection_settings(value):
    """Transfer liquid detection, mm in the editor and steps on the robot."""
    settings = {**LIQUID_DETECTION_DEFAULTS, **(value or {})}
    unknown = set(settings) - set(LIQUID_DETECTION_DEFAULTS)
    if unknown:
        raise ValueError(f'Unsupported liquid detection settings: {sorted(unknown)}')
    if settings['when'] not in ('off', 'first_draw', 'every_draw'):
        raise ValueError('liquid detection: when must be off, first_draw or every_draw')
    if settings['mode'] not in ('by_level', 'together', 'one_at_a_time', 'on_contact'):
        raise ValueError('liquid detection: mode must be by_level, together, one_at_a_time or on_contact')
    if settings['mismatch_response'] not in ('proceed', 'pause', 'fail'):
        raise ValueError('liquid detection: mismatch_response must be proceed, pause or fail')
    steps = {}
    for key in ('submerge_mm', 'follow_mm', 'floor_clearance_mm', 'level_tolerance_mm'):
        mm = Decimal(str(settings[key]))
        if mm < 0 or mm > 20:
            raise ValueError(f'liquid detection: {key} must be between 0 and 20 mm')
        steps[key.replace('_mm', '_steps')] = int((mm * Z_STEPS_PER_MM).to_integral_value())
    return settings, steps


def positioned_transfer_recipes(inputs, detected_wells=None):
    """Position around a resolved recipe; the native owner alone expands strokes.

    detected_wells carries legacy (location_id, well) pairs or named holder
    (holder, target, channel) identities already searched across this method.
    """
    from bioxp_workflow_authoring import native_intent, TransferEndpoint
    from bioxp_holder_endpoints import holder_row, validate_holder_channels
    allowed = {'source', 'destination', 'channels', 'volume_ul', 'aspirate_speed', 'recipe',
               'source_position_flag', 'destination_position_flag',
               'source_lift_height_steps', 'destination_lift_height_steps', 'liquid_detection',
               'source_liquid_channels', 'source_expected_ul', 'source_vessel_geometry', 'source_plate_type'}
    if set(inputs) - allowed:
        raise ValueError(f'Unsupported class Transfer fields: {sorted(set(inputs) - allowed)}')
    source, destination = inputs['source'], inputs['destination']
    for endpoint in (source, destination):
        TransferEndpoint.model_validate(endpoint)
        validate_holder_channels(endpoint.get('target'), inputs['channels'])
        validate_holder_channels(endpoint.get('target'), inputs['recipe'].get('channels'))
    names = {'source_position_flag': 'source move height', 'destination_position_flag': 'destination move height',
             'source_lift_height_steps': 'source lift height', 'destination_lift_height_steps': 'destination lift height'}
    missing = [label for key, label in names.items() if key not in inputs]
    if missing:
        raise ValueError(f'Transfer still needs: {", ".join(missing)} (set the move and lift heights in the step editor)')
    multi = inputs['recipe'].get('mode') == 'multi'
    samples = len(inputs['recipe'].get('multi', {}).get('aliquots', [])) if multi else 1
    if not source['wells'] or not samples or len(source['wells']) * samples != len(destination['wells']):
        raise ValueError('Transfer requires one destination reference per source and authored aliquot' if multi
                         else 'Transfer requires equal nonempty reference-well pairs')
    # Transfers saved before liquid detection keep their calibrated lowering; new
    # transfers carry liquid_detection (an empty object means the defaults).
    detection, detection_steps = liquid_detection_settings(inputs['liquid_detection']) if 'liquid_detection' in inputs \
        else liquid_detection_settings({'when': 'off'})
    if detected_wells is None:
        detected_wells = set()
    recipes = []
    for pair, sw in enumerate(source['wells']):
        destinations = destination['wells'][pair * samples:(pair + 1) * samples]
        dw = destinations[-1]
        recipe = deepcopy(inputs['recipe'])
        def position(operation, side, well):
            endpoint = inputs[side]
            params = {'operation': operation, 'location_id': endpoint['location_id']}
            if 'target' in endpoint:
                if operation == 'move':
                    return {'operation': 'position', 'positioning': native_intent({
                        'operation': 'move', 'target': endpoint['target'], 'camera_offset': False})}
                params['holder_row'] = holder_row(endpoint['target'])
            if operation == 'move':
                params.update(well=well, position_flag=inputs[side + '_position_flag'])
            elif operation == 'lift':
                params['height_steps'] = inputs[side + '_lift_height_steps']
            return {'operation': 'position', 'positioning': native_intent(params)}
        recipe['before_leading_air'] = [position('move', 'source', sw)] + recipe.get('before_leading_air', [])
        # Search precedes ordinary calibrated lowering; authored retraction and
        # post-dispense motions precede ordinary lifts. Never reorder the arrays.
        key = (int(source['location_id']), str(sw).upper())
        # Named alignment plus selected physical channels is distinct from a legacy
        # trough reference and from every other holder alignment. Do not mark the
        # unselected tubes searched when one channel draws.
        keys = {('holder', source['target'], channel) for channel in inputs['channels']} if 'target' in source else {key}
        detect = detection['when'] == 'every_draw' or (detection['when'] == 'first_draw' and not keys <= detected_wells)
        if detect and recipe.get('aspiration_tracking') is None:
            # The search replaces the calibrated lower: Z stops on each channel's surface.
            detected_wells.update(keys)
            planned = inputs.get('source_liquid_channels')
            expected_ul = (inputs.get('source_expected_ul') or [None] * (pair + 1))[pair]
            geometry = inputs.get('source_vessel_geometry') or {}
            check = {'expected_ul': expected_ul, 'table': geometry.get('height_to_volume'),
                     'gap_mm': geometry.get('calibrated_low_gap_mm'),
                     'tolerance_mm': float(detection['mismatch_tolerance_mm']),
                     'tolerance_fraction': float(detection['mismatch_tolerance_percent']) / 100,
                     'response': detection['mismatch_response']} if expected_ul else None
            recipe['liquid_detection'] = {'location_id': key[0], 'expected': bool(detection['expected']),
                **({'holder_row': holder_row(source['target'])} if 'target' in source else {}),
                'on_contact_delay_ms': int(detection['on_contact_delay_ms']),
                **({'volume_check': check} if check else {}),
                **({'expected_channels': planned[pair]} if detection['expected'] and planned else {}),
                'mode': detection['mode'], 'start_mode': detection['start_mode'],
                'search_speed_native': detection['search_speed_native'], 'sensing': detection['sensing'],
                'detection_id': (f"pair-{pair}-{source['target']}-channels-" + '-'.join(map(str, sorted(inputs['channels']))))
                    if 'target' in source else f'pair-{pair}-{key[1]}', **detection_steps,
                # Source plate profile, so the robot can apply a saved plate-type depth offset.
                **({'plate_type': str(inputs['source_plate_type'])} if inputs.get('source_plate_type') else {})}
            recipe['before_liquid'] = recipe.get('before_liquid', [])
        else:
            recipe['before_liquid'] = recipe.get('before_liquid', []) + [position('lower', 'source', sw)]
        recipe['after_liquid'] = recipe.get('after_liquid', []) + [position('lift', 'source', sw)]
        if multi:
            m = recipe['multi']
            if m.get('conditioning_back_to_source_count', 0):
                m['conditioning_before'] = [position('move', 'source', sw), position('lower', 'source', sw)] + m['conditioning_before']
                m['conditioning_after'] = m['conditioning_after'] + [position('lift', 'source', sw)]
            for index, (aliquot, well) in enumerate(zip(m['aliquots'], destinations)):
                aliquot['before'] = [position('move', 'destination', well), position('lower', 'destination', well)] + aliquot['before']
                # The last normal lift follows after_dispense/final empty when
                # there is no separate authored excess destination.
                if index < samples - 1 or m.get('excess') is not None:
                    aliquot['after'] = aliquot['after'] + [position('lift', 'destination', well)]
        else:
            recipe['before_dispense'] = [position('move', 'destination', dw), position('lower', 'destination', dw)] + recipe.get('before_dispense', [])
        if recipe.get('final_empty_speed_ul_s') is None and (not multi or recipe['multi'].get('excess') is None):
            recipe['after_dispense'] = recipe.get('after_dispense', []) + [position('lift', 'destination', dw)]
        recipes.append(recipe)
    return recipes


class RepresentationErrors(ValueError):
    """Every per-step representation error, each addressed to its occurrence."""
    def __init__(self, issues):
        super().__init__(issues[0]['message'])
        self.issues = issues


def prepare_occurrences(occurrences, method, dependencies):
    """Attach logical accounting without changing native addressing or admission."""
    result, notices, resolutions, issues = [], [], [], []
    if any(not isinstance(o.get('inputs'), dict) for o in occurrences):
        raise ValueError('Action inputs must be an object')
    deck, deck_issues = planning_deck(method)
    issues.extend(deck_issues)
    profiles = {p['id']: p for p in dependencies.get('labware_profiles', [])}
    labware = deepcopy(deck.get('labware', []))
    # Wells holding liquid during the run: starting deck assignments, then every dispense.
    planned_labware = {str(a.get('labware_id')) for a in deck.get('assignments', [])}
    filled = {(str(a.get('labware_id')), str(a.get('well', '')).upper()) for a in deck.get('assignments', [])}
    well_ul = {}
    for a in deck.get('assignments', []):
        try:
            k = (str(a.get('labware_id')), str(a.get('well', '')).upper())
            well_ul[k] = well_ul.get(k, 0.0) + float(a['volume_ul'])
        except (KeyError, TypeError, ValueError):
            pass
    expanded = []
    count = sum(len(o['inputs'].get('transfers', [])) if o['action'] in ('distribute', 'consolidate') and o['inputs'].get('mode') == 'repeated_single' else 1 for o in occurrences)
    if count > 10000:
        raise ValueError('Compound expansion exceeds 10000 logical transfers')
    for original in occurrences:
        if original['action'] in ('distribute', 'consolidate'):
            inputs = original['inputs']
            if inputs.get('mode') == 'repeated_single':
                if set(inputs) != {'mode', 'transfers'} or not isinstance(inputs['transfers'], list) or not inputs['transfers']:
                    raise ValueError('Repeated-single compound requires a nonempty explicit transfers list')
                if len(expanded) + len(inputs['transfers']) > 10000:
                    raise ValueError('Compound expansion exceeds 10000 logical transfers')
                for index, transfer in enumerate(inputs['transfers']):
                    expanded.append({**deepcopy({k: v for k, v in original.items() if k != 'inputs'}), 'action': 'transfer', 'inputs': deepcopy(transfer),
                        'occurrence_id': original['occurrence_id'] + f'/transfer/{index}',
                        'compound_parent': original['occurrence_id'], 'compound_index': index})
            elif original['action'] == 'distribute' and inputs.get('mode') == 'multi':
                if inputs.get('recipe', {}).get('mode') != 'multi':
                    raise ValueError('True multi-distribute requires a complete multi recipe')
                expanded.append({**deepcopy(original), 'action': 'liquid_recipe',
                    'inputs': {k: deepcopy(v) for k, v in inputs.items() if k != 'mode'}})
            else:
                raise ValueError('Choose explicit repeated_single transfers; true multi distribute uses mode multi and a native recipe')
        else:
            expanded.append(original)
    failures = []
    for original in expanded:
        row = deepcopy(original)
        inputs = row['inputs']
        if row['action'] == 'native_intent' and isinstance(inputs, dict):
            row['action'] = inputs.pop('operation', None)
        if row['action'] == 'load_tip':
            row['action'] = 'tip_pickup'
            inputs.setdefault('channels', [0, 1, 2, 3])  # native pickup is always four-channel
        if not isinstance(inputs, dict):
            raise ValueError('Action inputs must be an object')
        try:
            from bioxp_method_deck import resolve_occurrence_materials
            materials = resolve_occurrence_materials(row, method, dependencies)
            if materials:
                row['material_endpoints'] = materials
            explicit_final_empty = (
                row['action'] == 'transfer'
                and isinstance(inputs.get('recipe'), dict)
                and 'final_empty_speed_ul_s' in inputs['recipe']
            )
            if row['action'] == 'transfer' and 'liquid' in inputs:
                prepare_class_transfer(inputs)
            conditioned = row['action'] == 'transfer' and 'liquid' in inputs and conditioned_single(inputs, dependencies)
            class_entry = _resolve_liquid_entry(inputs.get('liquid'), 'liquid_class', dependencies)
            water_entry = _resolve_liquid_entry(inputs.get('liquid'), 'water', dependencies)
            measured = ((class_entry or {}).get('context') or {}).get('target_volume_ul')
            if measured is None:
                measured = ((water_entry or {}).get('context') or {}).get('target_volume_ul')
            resolution = liquid_resolution(inputs, dependencies)
            if resolution:
                mismatches = [i for i in resolution['issues'] if i.get('code') == 'liquid_context_mismatch']
                if mismatches and isinstance(inputs.get('recipe'), dict):
                    rec = inputs['recipe']
                    missing_core = (
                        rec.get('aspiration_speed_ul_s') is None
                        or (rec.get('commanded_aspiration_ul') is None and rec.get('selected_correction') is None)
                        or (rec.get('mode', 'single') == 'single' and not rec.get('dispense_segments'))
                    )
                    if missing_core:
                        raise ValueError(' '.join(i['message'] for i in mismatches))
            if row['action'] == 'transfer' and resolution:
                scale_class_volume(inputs['recipe'], inputs.get('volume_ul'), measured)
                if conditioned:
                    apply_conditioning(inputs['recipe'], inputs.get('volume_ul'))
                default_single_blowout(inputs['recipe'], explicit=explicit_final_empty, conditioned=conditioned)
                default_transfer_timeout(inputs['recipe'])
            elif row['action'] == 'transfer' and isinstance(inputs.get('recipe'), dict):
                inputs['recipe'].setdefault('final_empty_speed_ul_s', None)
            if row['action'] in ('transfer', 'liquid_recipe') and isinstance(inputs.get('recipe'), dict):
                validate_single_recipe_volume_conservation(inputs['recipe'])
        except ValueError as exc:
            failures.append({'code': 'representation_error', 'category': 'representation', 'message': str(exc),
                'path': row.get('path', ''), 'step_id': row.get('step_id'), 'occurrence_id': row['occurrence_id']})
            continue
        if resolution:
            resolutions.append({'occurrence_id': row['occurrence_id'], **resolution})
            notices.extend({'occurrence_id': row['occurrence_id'], 'step_id': row['step_id'], **n} for n in resolution['water_substitutions'])
            issues.extend({'occurrence_id': row['occurrence_id'], **i} for i in resolution['issues'])
        if row['action'] == 'transfer' and 'channel_transfers' not in inputs:
            try:
                endpoints = []
                for key in ('source', 'destination'):
                    endpoint = inputs[key]
                    from bioxp_workflow_authoring import _NATIVE
                    station = _NATIVE['locations'].get(str(int(endpoint['location_id'])))
                    candidates = [x for x in labware if (x.get('id') == endpoint['labware_id'] if 'labware_id' in endpoint else x.get('station') == station)]
                    if len(candidates) != 1:
                        raise ValueError(f'{key}: stable labware identity is unknown or ambiguous')
                    vessel = candidates[0]
                    geometry = profiles.get(vessel.get('profile_id'), {}).get('native_addressing')
                    if not geometry:
                        raise ValueError(f'{key}: pinned signed channel addressing is unknown')
                    endpoints.append([[{'labware_id': vessel['id'], **c} for c in channel_wells(well, inputs['channels'],
                        row_increment=geometry['row_increment'], column_increment=geometry['column_increment'],
                        reference_channel=geometry['reference_channel'])] for well in endpoint['wells']])
                multi = inputs.get('recipe', {}).get('multi') if inputs.get('recipe', {}).get('mode') == 'multi' else None
                samples = len(multi.get('aliquots', [])) if isinstance(multi, dict) else 1
                if not samples or len(endpoints[0]) * samples != len(endpoints[1]):
                    raise ValueError('Source/destination head-reference pair count differs')
                inputs['channel_transfers'] = [
                    {'channel': src['channel'], 'source': {'labware_id': src['labware_id'], 'well': src['well'],
                                **({'target': inputs['source']['target']} if 'target' in inputs['source'] else {})},
                     'destination': {'labware_id': dst['labware_id'], 'well': dst['well'],
                                     **({'target': inputs['destination']['target']} if 'target' in inputs['destination'] else {})},
                     'volume_ul': inputs['volume_ul'], 'pair_index': pair // samples,
                     **({'aliquot_index': pair % samples} if multi is not None else {})}
                    for pair, destinations in enumerate(endpoints[1])
                    for src, dst in zip(endpoints[0][pair // samples], destinations)]
            except (KeyError, ValueError, TypeError) as exc:
                issues.append({'code': 'liquid_geometry_unknown', 'category': 'advisory',
                    'occurrence_id': row['occurrence_id'], 'message': str(exc)})
        if row['action'] in {'aspirate', 'dispense', 'mix'} and 'channel_transfers' not in inputs:
            inputs['channel_transfers'] = [{'channel': channel, 'volume_ul': None,
                'commanded_displacement_ul': inputs.get('volume_ul'), 'air_ul': None}
                for channel in inputs.get('channels', [])]
        if row['action'] == 'transfer':
            recipe = inputs.get('recipe')
            for effect in inputs.get('channel_transfers', []):
                if recipe is None:
                    effect.setdefault('commanded_displacement_ul', inputs.get('volume_ul'))
                    effect.setdefault('air_ul', None)
                else:
                    effect.setdefault('commanded_displacement_ul', recipe.get('commanded_aspiration_ul'))
                    airs = [recipe.get(key) for key in ('leading_air', 'trailing_air')]
                    try:
                        effect.setdefault('air_ul', format(sum((Decimal(str(a['volume_ul'])) if a is not None else Decimal(0) for a in airs)), 'f'))
                    except (KeyError, ArithmeticError):
                        effect.setdefault('air_ul', None)
                    effect['dispense_segments'] = deepcopy(recipe.get('dispense_segments'))
                    effect['final_empty_tip'] = recipe.get('final_empty_speed_ul_s') is not None
        if row['action'] == 'transfer' and isinstance(inputs.get('liquid_detection'), dict) and inputs.get('channel_transfers'):
            # Per pair: channels whose source well holds liquid per the plan. Labware the
            # plan says nothing about keeps "every channel expected".
            by_pair = {}
            for effect in inputs['channel_transfers']:
                src = effect.get('source') or {}
                vessel = str(src.get('labware_id'))
                held = vessel not in planned_labware or (vessel, str(src.get('well', '')).upper()) in filled
                channels = by_pair.setdefault(effect.get('pair_index', 0), [])
                if held and effect['channel'] not in channels:
                    channels.append(effect['channel'])
            inputs['source_liquid_channels'] = [sorted(by_pair.get(i, [])) for i in range(len(inputs['source']['wells']))]
            # Expected volume in each source well at this draw (plan amounts +/- earlier transfers).
            expected = {}
            for effect in inputs['channel_transfers']:
                src = effect.get('source') or {}
                k = (str(src.get('labware_id')), str(src.get('well', '')).upper())
                if k in well_ul:
                    expected.setdefault(effect.get('pair_index', 0), {})[str(effect['channel'])] = round(well_ul[k], 3)
            inputs['source_expected_ul'] = [expected.get(i) for i in range(len(inputs['source']['wells']))]
            vessel = next((x for x in labware if x.get('id') == (inputs['channel_transfers'][0].get('source') or {}).get('labware_id')), {})
            if vessel.get('profile_id'):
                inputs['source_plate_type'] = str(vessel['profile_id'])
            geometry = profiles.get(vessel.get('profile_id'), {}).get('vessel_geometry')
            if isinstance(geometry, dict):
                inputs['source_vessel_geometry'] = {k: geometry.get(k) for k in ('height_to_volume', 'calibrated_low_gap_mm')}
        for effect in inputs.get('channel_transfers', []) if row['action'] == 'transfer' else []:
            dst, src = effect.get('destination') or {}, effect.get('source') or {}
            filled.add((str(dst.get('labware_id')), str(dst.get('well', '')).upper()))
            try:
                moved = float(effect.get('volume_ul'))
            except (TypeError, ValueError):
                continue
            s_key = (str(src.get('labware_id')), str(src.get('well', '')).upper())
            d_key = (str(dst.get('labware_id')), str(dst.get('well', '')).upper())
            if s_key in well_ul:
                well_ul[s_key] = max(0.0, well_ul[s_key] - moved)
            if d_key in well_ul or d_key[0] in planned_labware:
                well_ul[d_key] = well_ul.get(d_key, 0.0) + moved
        result.append(row)
        if row['action'] == 'plate_move' and 'labware_id' in inputs:
            for vessel in labware:
                if vessel.get('id') == inputs['labware_id']:
                    vessel['station'] = inputs.get('target_location')
                    if vessel.get('profile_id'):
                        # The robot's saved plate profile (gripper heights) is keyed by this id.
                        inputs.setdefault('plate_type', str(vessel['profile_id']))
    if failures:
        raise RepresentationErrors(failures)
    policy = method.get('tip_policy', 'manual')
    if policy is None:
        policy = 'manual'
    if not isinstance(policy, (dict, str)):
        raise ValueError('Tip policy must be a mode or policy object')
    mode = policy if isinstance(policy, str) else policy.get('mode', 'manual')
    if mode not in {'manual', 'per_transfer', 'per_source', 'per_step'}:
        raise ValueError(f'Unknown executable tip policy {mode!r}')
    planned = plan_tip_policy(result, policy)
    by_id = {r['occurrence_id']: r for r in result}
    for row in planned['occurrences']:
        if 'generated_by' in row:
            parent = by_id[row['generated_by']['occurrence_id']]
            for key in ('path', 'call_path', 'loop_path', 'group_path', 'on_error'):
                row[key] = deepcopy(parent[key])
    return planned['occurrences'], resolutions, notices, issues + planned['issues']


def emission_inputs(occurrence):
    inputs = deepcopy(occurrence['inputs'])
    inputs.pop('channel_transfers', None)
    if occurrence['action'] in {'plate_move', 'move_cover', 'plate_catch', 'plate_release', 'plate_press', 'gripper_catch', 'gripper_release', 'gripper_press'}:
        inputs.pop('labware_id', None)  # stable logical identity is retained in occurrence metadata, not a device setting
    if occurrence['action'] == 'transfer':
        for name in ('source', 'destination'):
            if isinstance(inputs.get(name), dict):
                inputs[name].pop('labware_id', None)
    return inputs


def planning_deck(method):
    """Project usable planning rows only; malformed retained data is advisory."""
    raw = method.get('deck_plan', {})
    issues = []
    def unknown(path):
        issues.append({'code': 'planning_unknown', 'category': 'advisory', 'path': path,
                       'message': 'Retained planning value cannot be projected; native intent is unchanged.'})
    if not isinstance(raw, dict):
        unknown('/method/deck_plan')
        return {}, issues
    deck = deepcopy(raw)
    for key, required in (('labware', ('id',)), ('assignments', ('labware_id', 'well'))):
        rows = raw.get(key, [])
        deck[key] = []
        if not isinstance(rows, list):
            unknown('/method/deck_plan/' + key)
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in required):
                unknown(f'/method/deck_plan/{key}/{index}')
            else:
                deck[key].append(deepcopy(row))
    return deck, issues


def initial_state(method, explicit):
    state = deepcopy(explicit or {})
    if not isinstance(state, dict) or any(key in state and not isinstance(state[key], dict)
            for key in ('labware', 'vessels', 'channels')):
        raise ValueError('Initial planning state/maps are not objects; retained raw assumptions are unprojectable')
    deck, _ = planning_deck(method)
    for vessel in deck.get('labware', []):
        state.setdefault('labware', {}).setdefault(vessel['id'], deepcopy(vessel))
    planned_vessels = {}
    for assignment in deck.get('assignments', []):
        key = f"{assignment['labware_id']}:{assignment['well']}"
        if key not in planned_vessels:
            planned_vessels[key] = {'volume_ul': assignment.get('volume_ul'),
                'materials': [assignment['material_id']] if 'material_id' in assignment else None,
                'assignments': [deepcopy(assignment)]}
        else:
            vessel = planned_vessels[key]
            vessel['assignments'].append(deepcopy(assignment))
            if isinstance(vessel['materials'], list) and 'material_id' in assignment:
                if assignment['material_id'] not in vessel['materials']:
                    vessel['materials'].append(assignment['material_id'])
            else:
                vessel['materials'] = None
            try:
                left, right = Decimal(str(vessel['volume_ul'])), Decimal(str(assignment.get('volume_ul')))
                vessel['volume_ul'] = format(left + right, 'f') if left.is_finite() and right.is_finite() else None
            except ArithmeticError:
                vessel['volume_ul'] = None
    for key, value in planned_vessels.items():
        state.setdefault('vessels', {}).setdefault(key, value)
    from bioxp_method_deck import seed_state
    return seed_state(method, state)
