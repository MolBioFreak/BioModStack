"""Named holder identity shared by Transfer and Move authoring; no coordinates."""
HOLDER_TARGETS = [f'LOC_TROUGH_{kind}_ROW_{row}{suffix}' for kind in ('MICRO', 'PCR') for row in (1, 2)
                  for suffix in ([''] if kind == 'MICRO' else [''] + [f'_WELL_{well}' for well in range(1, 9)])]

EXPLICIT_CHANNELS = {f'LOC_TROUGH_MICRO_ROW_{row}_SLOT_{slot}_P{gun}': gun - 1
                     for row in (1, 2) for slot in range(1, 5) for gun in range(1, 5)}
HOLDER_TARGETS.extend(EXPLICIT_CHANNELS)


def validate_holder_channels(target, channels):
    if target in EXPLICIT_CHANNELS and channels != [EXPLICIT_CHANNELS[target]]:
        raise ValueError(f'{target} requires only pipette P{EXPLICIT_CHANNELS[target] + 1}')


def holder_row(target):
    if target not in HOLDER_TARGETS:
        raise ValueError('target: expected an exact Bulk reagent holder target')
    return target.removeprefix('LOC_TROUGH_').split('_WELL_')[0].split('_SLOT_')[0].lower()
