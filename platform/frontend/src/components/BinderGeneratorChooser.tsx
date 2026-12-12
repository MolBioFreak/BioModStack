import { useState } from 'react';
import type { SelectedTarget } from './TargetAntigenSelector';
import type { ExistingDeNovoGenerator } from './deNovoGeneratorSelection';

export interface BinderSourceHandoff {
    target?: { reference?: Omit<SelectedTarget, 'file'>; path: string; name?: string; source?: string; modelNumber?: number | null; chain?: string | null; residues?: string[] };
    framework?: { path: string; name?: string };
}
export type BinderNativeRoute = ({ modelId: string; mode: string } | { templateId: string }) & {
    /** Destination-owned values take precedence over compatible inherited sources. */
    initialDraft?: Record<string, UntypedApiValue>;
    sources?: BinderSourceHandoff;
};
type Modality = 'antibody' | 'protein' | 'ligand' | 'seeded';
const formats: Array<[Modality, string]> = [
    ['antibody', 'Antibody / VHH'], ['protein', 'General protein binder'],
    ['ligand', 'Ligand / nucleotide binding'], ['seeded', 'Existing PPIFlow partial-flow request'],
];

function initialModality(generator: ExistingDeNovoGenerator | null, activeModelId?: string, activeMode?: string): Modality {
    if (activeModelId === 'boltzgen' && ['ligand_binder', 'ntp_binder', 'scaffold_around_ligand'].includes(activeMode ?? '')) return 'ligand';
    if (activeModelId === 'opendde' || generator === 'opendde_co' || generator === 'bindcraft2') return 'protein';
    if (activeMode === 'protein_binder' || activeMode === 'peptide_binder') return 'protein';
    if (activeMode === 'antibody_binder' || activeMode === 'nanobody_binder') return 'antibody';
    if (generator === 'ppiflow') return 'seeded';
    return 'antibody';
}

/** Select intent first; hand each engine to its own existing authoring contract. */
export function BinderGeneratorChooser({ generator, onSelect, onOpenNativeRoute, activeModelId, activeMode }: {
    generator: ExistingDeNovoGenerator | null;
    onSelect: (generator: ExistingDeNovoGenerator) => void;
    onOpenNativeRoute?: (route: BinderNativeRoute) => void;
    activeModelId?: string;
    activeMode?: string;
}) {
    const [format, setFormat] = useState<Modality>(() => initialModality(generator, activeModelId, activeMode));
    const isRouteActive = (modelId: string, mode: string) => activeModelId === modelId && activeMode === mode;
    const button = (label: string, engine: ExistingDeNovoGenerator) => <button type="button" aria-pressed={generator === engine && !activeModelId}
        className="rounded-lg border p-3 text-left" onClick={() => engine === 'boltzgen' && onOpenNativeRoute
            ? onOpenNativeRoute({ modelId: 'boltzgen', mode: 'nanobody_binder' })
            : engine === 'opendde_co' && onOpenNativeRoute
                ? onOpenNativeRoute({ modelId: 'opendde', mode: 'design_backbone' })
                : onSelect(engine)}>{label}</button>;
    const routeButton = (label: string, route: { modelId: string; mode: string; initialDraft?: Record<string, UntypedApiValue> }, fallbackEngine?: ExistingDeNovoGenerator) => (
        <button
            key={`${route.modelId}:${route.mode}:${label}`}
            type="button"
            aria-pressed={isRouteActive(route.modelId, route.mode) || (fallbackEngine !== undefined && generator === fallbackEngine && !activeModelId)}
            className="rounded-lg border p-3 text-left"
            onClick={() => onOpenNativeRoute ? onOpenNativeRoute(route) : fallbackEngine ? onSelect(fallbackEngine) : undefined}
        >
            {label}
        </button>
    );
    return <section aria-label="Binder modality and generation engine" className="space-y-3">
        <label className="block">Binder format / objective
            <select aria-label="Binder format / objective" className="block w-full rounded border p-2" value={format} onChange={event => setFormat(event.target.value as Modality)}>
                {formats.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
            {format === 'antibody' && <>
                {button('BoltzGen', 'boltzgen')}
                {onOpenNativeRoute && <>
                    {routeButton('PPIFlow · antibody generation', { modelId: 'ppiflow', mode: 'antibody_binder' })}
                    {routeButton('PPIFlow · nanobody generation', { modelId: 'ppiflow', mode: 'nanobody_binder' })}
                </>}
            </>}
            {format === 'seeded' && button('PPIFlow · retained partial flow', 'ppiflow')}
            {(format === 'protein' || format === 'antibody') && button('BindCraft2 campaign', 'bindcraft2')}
            {format === 'protein' && <>
                {onOpenNativeRoute && <>
                    {routeButton('BoltzGen · protein binder', { modelId: 'boltzgen', mode: 'protein_binder' })}
                    {routeButton('BoltzGen · peptide', { modelId: 'boltzgen', mode: 'peptide_binder' })}
                    {routeButton('PPIFlow · protein binder generation', { modelId: 'ppiflow', mode: 'protein_binder' })}
                </>}
                {routeButton('OpenDDE v2-CO · protein binder', { modelId: 'opendde', mode: 'design_backbone', initialDraft: { opendde_design_task: 'binder_design', opendde_binder_polymer_type: 'protein' } }, 'opendde_co')}
            </>}
            {format === 'antibody' && <>
                {onOpenNativeRoute && routeButton('BoltzGen · antibody CDR design', { modelId: 'boltzgen', mode: 'antibody_binder' })}
                {routeButton('OpenDDE v2-CO · antibody / masked scaffold', { modelId: 'opendde', mode: 'design_backbone', initialDraft: { opendde_design_task: 'binder_design', opendde_binder_polymer_type: 'protein' } }, 'opendde_co')}
            </>}
            {format === 'ligand' && <>
                {onOpenNativeRoute && ([
                    ['ligand_binder', 'BoltzGen · ligand binder'], ['ntp_binder', 'BoltzGen · nucleotide binder'],
                    ['scaffold_around_ligand', 'BoltzGen · scaffold around ligand'],
                ] as const).map(([mode, label]) => routeButton(label, { modelId: 'boltzgen', mode }))}
                {routeButton('OpenDDE v2-CO · ligand / nucleic-acid binder', { modelId: 'opendde', mode: 'design_backbone', initialDraft: { opendde_design_task: 'binder_design' } }, 'opendde_co')}
            </>}
        </div>
        <p className="text-sm text-[var(--text-secondary)]">Choose an engine explicitly. Changing this filter does not rewrite the current request. Native model settings and route limits remain in effect.</p>
    </section>;
}
