import { StructureElement, Unit } from 'molstar/lib/mol-model/structure';
import { PluginBehavior } from 'molstar/lib/mol-plugin/behavior/behavior';
import type { ColorTheme } from 'molstar/lib/mol-theme/color';
import type { ThemeDataContext } from 'molstar/lib/mol-theme/theme';
import { Color } from 'molstar/lib/mol-util/color';
import { ParamDefinition as PD } from 'molstar/lib/mol-util/param-definition';

export const BMS_RESIDUE_SCALAR_COLOR_THEME_NAME = 'bms-residue-scalar';

const DEFAULT_FALLBACK_HEX = '#64748b';

export function parseHexToMolstarColor(raw: string | undefined, fallbackHex = DEFAULT_FALLBACK_HEX): Color {
    const candidate = (raw ?? '').trim().replace(/^#/, '');
    if (/^[0-9a-fA-F]{6}$/.test(candidate)) {
        return Color(Number.parseInt(candidate, 16));
    }
    const fb = fallbackHex.trim().replace(/^#/, '');
    return Color(Number.parseInt(/^[0-9a-fA-F]{6}$/.test(fb) ? fb : '64748b', 16));
}

export const BmsResidueScalarColorThemeParams = {
    colorMapJson: PD.Text('{}', { isHidden: true }),
    fallbackColor: PD.Text(DEFAULT_FALLBACK_HEX, { isHidden: true }),
};

export type BmsResidueScalarColorThemeProps = PD.Values<typeof BmsResidueScalarColorThemeParams>;

function buildColorLookup(colorMapJson: string): Map<string, Color> {
    const out = new Map<string, Color>();
    if (!colorMapJson || colorMapJson === '{}') return out;
    try {
        const parsed = JSON.parse(colorMapJson) as Record<string, string>;
        if (!parsed || typeof parsed !== 'object') return out;
        for (const [key, hex] of Object.entries(parsed)) {
            if (typeof hex === 'string' && hex.trim()) {
                out.set(key, parseHexToMolstarColor(hex));
            }
        }
    } catch {
        // Invalid serialized map falls back cleanly to uniform fallback color.
    }
    return out;
}

export function BmsResidueScalarColorTheme(
    _ctx: ThemeDataContext,
    props: BmsResidueScalarColorThemeProps,
): ColorTheme<typeof BmsResidueScalarColorThemeParams> {
    const lookup = buildColorLookup(props.colorMapJson);
    const fallback = parseHexToMolstarColor(props.fallbackColor);

    const color = (location: { kind: string; unit?: Unit; element?: StructureElement.UnitIndex }): Color => {
        if (!StructureElement.Location.is(location) || !Unit.isAtomic(location.unit)) {
            return fallback;
        }
        const { atomicHierarchy } = location.unit.model;
        const rI = atomicHierarchy.residueAtomSegments.index[location.element];
        const cI = atomicHierarchy.chainAtomSegments.index[location.element];
        const authSeqId = atomicHierarchy.residues.auth_seq_id.value(rI);
        const labelSeqId = atomicHierarchy.residues.label_seq_id.value(rI);
        const authAsymId = atomicHierarchy.chains.auth_asym_id.value(cI);
        const labelAsymId = atomicHierarchy.chains.label_asym_id.value(cI);

        return (
            lookup.get(`${authAsymId}:${authSeqId}`)
            ?? lookup.get(`${labelAsymId}:${labelSeqId}`)
            ?? lookup.get(`${authAsymId}${authSeqId}`)
            ?? lookup.get(`${labelAsymId}${labelSeqId}`)
            ?? lookup.get(String(authSeqId))
            ?? lookup.get(String(labelSeqId))
            ?? fallback
        );
    };

    return {
        factory: BmsResidueScalarColorTheme,
        granularity: 'group',
        color: color as ColorTheme<typeof BmsResidueScalarColorThemeParams>['color'],
        props,
        description: 'O(1) per-residue scalar track color theme for ESP, RMSF, C-alpha shift, and MSA conservation.',
    };
}

export const BmsResidueScalarColorThemeProvider: ColorTheme.Provider<
    typeof BmsResidueScalarColorThemeParams,
    typeof BMS_RESIDUE_SCALAR_COLOR_THEME_NAME
> = {
    name: BMS_RESIDUE_SCALAR_COLOR_THEME_NAME,
    label: 'BMS Residue Scalar Track',
    category: 'Custom',
    factory: BmsResidueScalarColorTheme,
    getParams: () => BmsResidueScalarColorThemeParams,
    defaultValues: PD.getDefaultValues(BmsResidueScalarColorThemeParams),
    isApplicable: (ctx) => Boolean(ctx.structure),
};

export const BmsResidueScalarColorBehavior = PluginBehavior.create({
    name: 'bms-residue-scalar-color-behavior',
    category: 'representation',
    display: {
        name: 'BMS Residue Scalar Color Theme',
        description: 'Registers plugin-local O(1) per-residue scalar coloring for structural analytics.',
    },
    ctor: class extends PluginBehavior.Handler {
        register(): void {
            this.ctx.representation.structure.themes.colorThemeRegistry.add(BmsResidueScalarColorThemeProvider);
        }

        unregister(): void {
            this.ctx.representation.structure.themes.colorThemeRegistry.remove(BmsResidueScalarColorThemeProvider);
        }
    },
});
