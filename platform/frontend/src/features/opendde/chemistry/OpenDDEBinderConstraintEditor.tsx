import React from 'react';
import {
    DEFAULT_OPENDDE_SETTINGS,
    OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../chemistryModel/types';
import { OpenDDEDistanceConstraintsSection } from './OpenDDEDistanceConstraintsSection';
import { OpenDDETfgGuidanceSection } from './OpenDDETfgGuidanceSection';

export interface OpenDDEBinderConstraintValue {
    distance_constraint?: OpenDDEDistanceConstraint;
    constraint?: OpenDDETfgConstraint;
    opendde_use_tfg_guidance?: boolean;
    opendde_tfg_rigid?: string[];
    opendde_enable_epitope_constraint?: boolean;
    opendde_epitope_max_distance?: number;
}

export interface ChainResidueIndexEntry {
    id: string;
    residues: Array<{ resNum: number; iCode?: string }>;
}

export interface OpenDDEBinderConstraintEditorProps {
    value: OpenDDEBinderConstraintValue;
    onChange: (patch: Partial<OpenDDEBinderConstraintValue>) => void;
    enableTf32?: boolean;
    selectedHotspots?: string[];
    binderEntityIndex?: number;
    binderEntityIndices?: number[];
    targetEntityIndex?: number;
    targetChains?: string[];
    targetChainResidues?: ChainResidueIndexEntry[];
    componentCount?: number;
    showBatchEpitopeToggle?: boolean;
    disabled?: boolean;
}

/** Parse hotspot tokens like 'A111', 'A:111', 'A45A', 'T45-50', or '111' grouped by chain, mapping author resNums to 1-based sequence positions when chainResidues is supplied. */
export function parseHotspotResiduesByChain(
    hotspots: string[],
    chainResidues?: ChainResidueIndexEntry[],
): Array<{ chain: string; positions: number[] }> {
    const lookupByChain = new Map<string, Map<string, number>>();
    for (const chain of chainResidues ?? []) {
        const map = new Map<string, number>();
        chain.residues.forEach((res, idx) => {
            const iCode = (res.iCode || '').trim();
            map.set(`${res.resNum}:${iCode}`, idx + 1);
            if (!iCode && !map.has(`${res.resNum}:`)) map.set(`${res.resNum}:`, idx + 1);
        });
        lookupByChain.set(chain.id, map);
    }
    const mapPosition = (chain: string, resNum: number, iCode = ''): number => {
        const chainMap = chain
            ? lookupByChain.get(chain)
            : (chainResidues?.length === 1 ? lookupByChain.get(chainResidues[0].id) : undefined);
        if (chainMap) {
            const mapped = chainMap.get(`${resNum}:${iCode}`);
            return mapped !== undefined ? mapped : -1;
        }
        return resNum;
    };
    const grouped = new Map<string, Set<number>>();
    const addPos = (chain: string, pos: number) => {
        if (!Number.isInteger(pos) || pos < 1) return;
        const bucket = grouped.get(chain) ?? new Set<number>();
        bucket.add(pos);
        grouped.set(chain, bucket);
    };
    for (const raw of hotspots) {
        const token = String(raw || '').trim();
        if (!token) continue;
        const explicitSingle = /^([^:]+):(-?[0-9]+)([A-Za-z]?)$/.exec(token);
        if (explicitSingle) {
            const chain = explicitSingle[1].trim();
            const resNum = Number(explicitSingle[2]);
            if (chain && Number.isSafeInteger(resNum)) {
                addPos(chain, mapPosition(chain, resNum, explicitSingle[3] || ''));
            }
            continue;
        }
        const explicitRange = /^([^:]+):(-?[0-9]+)[ ]*-[ ]*(-?[0-9]+)$/.exec(token);
        if (explicitRange) {
            const chain = explicitRange[1].trim();
            const lo = Number(explicitRange[2]);
            const hi = Number(explicitRange[3]);
            if (chain && Number.isSafeInteger(lo) && Number.isSafeInteger(hi) && hi >= lo && hi - lo <= 500) {
                for (let resNum = lo; resNum <= hi; resNum += 1) {
                    addPos(chain, mapPosition(chain, resNum));
                }
            }
            continue;
        }
        const compactRange = /^(?:([A-Za-z_][A-Za-z0-9_]*?)[ ]*)?(-?[0-9]+)[ ]*-[ ]*(-?[0-9]+)$/.exec(token);
        if (compactRange) {
            const chain = (compactRange[1] || '').trim();
            const lo = Number(compactRange[2]);
            const hi = Number(compactRange[3]);
            if (Number.isSafeInteger(lo) && Number.isSafeInteger(hi) && hi >= lo && hi - lo <= 500) {
                for (let resNum = lo; resNum <= hi; resNum += 1) {
                    addPos(chain, mapPosition(chain, resNum));
                }
            }
            continue;
        }
        const compactSingle = /^([A-Za-z_][A-Za-z0-9_]*?)(-?[0-9]+)([A-Za-z]?)$/.exec(token);
        if (compactSingle) {
            const chain = compactSingle[1].trim();
            const resNum = Number(compactSingle[2]);
            if (chain && Number.isSafeInteger(resNum)) {
                addPos(chain, mapPosition(chain, resNum, compactSingle[3] || ''));
            }
            continue;
        }
        const bareSingle = /^(-?[0-9]+)([A-Za-z]?)$/.exec(token);
        if (bareSingle) {
            const resNum = Number(bareSingle[1]);
            if (Number.isSafeInteger(resNum)) {
                addPos('', mapPosition('', resNum, bareSingle[2] || ''));
            }
        }
    }
    return Array.from(grouped.entries())
        .map(([chain, positions]) => ({ chain, positions: Array.from(positions).sort((a, b) => a - b) }))
        .filter((entry) => entry.positions.length > 0);
}

/** Parse residue positions from hotspot tokens like 'A111', 'A:111', 'T45-50', or '111'. */
export function parseHotspotResiduePositions(hotspots: string[]): number[] {
    const out = new Set<number>();
    for (const group of parseHotspotResiduesByChain(hotspots)) {
        for (const pos of group.positions) out.add(pos);
    }
    return Array.from(out).sort((a, b) => a - b);
}

export function isOpenDDEBinderGuided(value: OpenDDEBinderConstraintValue): boolean {
    const hasSite = (value.distance_constraint?.site?.length ?? 0) > 0;
    const hasPair = (value.distance_constraint?.pair?.length ?? 0) > 0;
    const hasTfgEpitope = (value.constraint?.epitope?.residues?.length ?? 0) > 0;
    const hasTfgContact = (value.constraint?.contact?.length ?? 0) > 0;
    const hasTfgMovable = (value.constraint?.movable_chains?.length ?? 0) > 0;
    return Boolean(
        value.opendde_use_tfg_guidance
        || value.opendde_enable_epitope_constraint
        || hasSite
        || hasPair
        || hasTfgEpitope
        || hasTfgContact
        || hasTfgMovable
        || (value.opendde_tfg_rigid?.length ?? 0) > 0,
    );
}

export const OpenDDEBinderConstraintEditor: React.FC<OpenDDEBinderConstraintEditorProps> = ({
    value,
    onChange,
    enableTf32 = true,
    selectedHotspots = [],
    binderEntityIndex = 1,
    binderEntityIndices,
    targetEntityIndex,
    targetChains,
    targetChainResidues,
    componentCount = 2,
    showBatchEpitopeToggle = false,
    disabled = false,
}) => {
    const guided = isOpenDDEBinderGuided(value);
    const effectiveBinderEntities = (binderEntityIndices && binderEntityIndices.length > 0)
        ? binderEntityIndices
        : [binderEntityIndex];
    const effectiveTargetStart = targetEntityIndex ?? (Math.max(...effectiveBinderEntities) + 1);
    const hotspotGroups = parseHotspotResiduesByChain(selectedHotspots, targetChainResidues);
    const totalHotspotCount = hotspotGroups.reduce((sum, group) => sum + group.positions.length, 0);
    const orderedTargetChains = (() => {
        const explicit = (targetChains ?? []).map((c) => c.trim()).filter(Boolean);
        const fromResidues = (targetChainResidues ?? []).map((c) => c.id.trim()).filter(Boolean);
        const base = explicit.length > 0 ? explicit : fromResidues;
        const observed = hotspotGroups.map((g) => g.chain).filter(Boolean);
        return [...new Set([...base, ...observed])];
    })();
    const targetEntityForChain = (chain: string): number => {
        if (!chain) return effectiveTargetStart;
        const idx = orderedTargetChains.indexOf(chain);
        return effectiveTargetStart + (idx >= 0 ? idx : 0);
    };
    const maxTargetEntity = orderedTargetChains.length > 0
        ? effectiveTargetStart + orderedTargetChains.length - 1
        : effectiveTargetStart;
    const effectiveComponentCount = Math.max(2, componentCount, maxTargetEntity);
    const maxDist = Math.min(
        OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
        Math.max(1, Number(value.opendde_epitope_max_distance ?? 8.0) || 8.0),
    );

    const tfgSettings: OpenDDESettings = {
        ...DEFAULT_OPENDDE_SETTINGS,
        opendde_enable_tf32: enableTf32,
        opendde_use_tfg_guidance: Boolean(value.opendde_use_tfg_guidance),
        opendde_tfg_rigid: Array.isArray(value.opendde_tfg_rigid) ? value.opendde_tfg_rigid : [],
    };

    const applyHotspotsToSiteConstraint = () => {
        if (totalHotspotCount === 0) return;
        const existingPairs = value.distance_constraint?.pair ?? [];
        const siteSelectors = hotspotGroups.map((group) => ({
            entity: targetEntityForChain(group.chain),
            positions: group.positions,
        }));
        const nextDist: OpenDDEDistanceConstraint = {
            site: [
                {
                    source: effectiveBinderEntities.map((entity) => ({ entity })),
                    site: siteSelectors,
                    max_distance: maxDist,
                },
            ],
            ...(existingPairs.length > 0 ? { pair: existingPairs } : {}),
        };
        onChange({ distance_constraint: nextDist });
    };

    const applyHotspotsToTfgEpitope = () => {
        if (totalHotspotCount === 0) return;
        const existing = value.constraint ?? {};
        const residues = hotspotGroups.flatMap((group) => {
            const entity = targetEntityForChain(group.chain);
            return group.positions.map((position) => ({
                entity,
                copy: 1,
                position,
            }));
        });
        const nextConstraint: OpenDDETfgConstraint = {
            ...existing,
            epitope: {
                residues,
                paratope: existing.epitope?.paratope ?? 'cdr',
                min_fraction: existing.epitope?.min_fraction ?? 0.3,
            },
        };
        onChange({
            opendde_use_tfg_guidance: true,
            constraint: nextConstraint,
        });
    };

    const clearAllConditioning = () => {
        onChange({
            distance_constraint: undefined,
            constraint: undefined,
            opendde_use_tfg_guidance: false,
            opendde_tfg_rigid: [],
            ...(showBatchEpitopeToggle ? { opendde_enable_epitope_constraint: false } : {}),
        });
    };

    return (
        <div
            className="space-y-3 rounded border border-slate-700/80 bg-slate-900/50 p-3"
            data-opendde-binder-constraint-editor="true"
            data-opendde-conditioning={guided ? 'epitope_guided' : 'blind'}
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <div className="text-xs font-semibold text-violet-200">
                        OpenDDE v2 Validation Conditioning
                    </div>
                    <p className="text-[11px] text-slate-400">
                        {guided
                            ? 'Epitope-guided mode active (child jobs are explicitly tagged epitope_guided in provenance and Results).'
                            : 'Unconstrained blind refolding (default; no epitope constraints, templates, or pose leakage).'}
                    </p>
                </div>
                {guided && (
                    <button
                        type="button"
                        disabled={disabled}
                        onClick={clearAllConditioning}
                        className="rounded border border-slate-600 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                    >
                        Reset to blind
                    </button>
                )}
            </div>

            {showBatchEpitopeToggle && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 rounded border border-slate-800 bg-slate-950/50 p-2">
                    <label className="flex items-center gap-2 text-xs text-slate-300">
                        <input
                            type="checkbox"
                            aria-label="Enable epitope distance constraint"
                            checked={Boolean(value.opendde_enable_epitope_constraint)}
                            disabled={disabled}
                            onChange={(e) => onChange({ opendde_enable_epitope_constraint: e.target.checked })}
                        />
                        Auto-apply selected antigen hotspots as site distance constraint
                    </label>
                    <label className="block text-xs text-slate-400">
                        Epitope max distance (Å, &lt;= {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM})
                        <input
                            type="number"
                            aria-label="OpenDDE epitope max distance"
                            min={1}
                            max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                            step={0.5}
                            disabled={disabled}
                            value={maxDist}
                            onChange={(e) => {
                                const parsed = Number(e.target.value);
                                if (Number.isFinite(parsed)) {
                                    onChange({
                                        opendde_epitope_max_distance: Math.min(
                                            OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
                                            Math.max(1, parsed),
                                        ),
                                    });
                                }
                            }}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-200"
                        />
                    </label>
                </div>
            )}

            {totalHotspotCount > 0 && (
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-300">
                    <span>Selected hotspots ({totalHotspotCount} residues):</span>
                    <button
                        type="button"
                        disabled={disabled}
                        onClick={applyHotspotsToSiteConstraint}
                        className="rounded border border-violet-500/60 bg-violet-950/50 px-2 py-0.5 text-[11px] text-violet-200 hover:bg-violet-900/60"
                    >
                        Use hotspots for site constraint
                    </button>
                    <button
                        type="button"
                        disabled={disabled}
                        onClick={applyHotspotsToTfgEpitope}
                        className="rounded border border-violet-500/60 bg-violet-950/50 px-2 py-0.5 text-[11px] text-violet-200 hover:bg-violet-900/60"
                    >
                        Use hotspots for TFG epitope
                    </button>
                </div>
            )}

            {Boolean(value.opendde_use_tfg_guidance) && enableTf32 && (
                <p
                    role="note"
                    data-opendde-tf32-advisory="true"
                    className="rounded border border-amber-600/50 bg-amber-950/40 px-2.5 py-1.5 text-[11px] text-amber-200"
                >
                    Advisory: TF32 is currently enabled. Disabling TF32 can improve numerical stability under TFG guidance (your TF32 setting is left unchanged).
                </p>
            )}

            <p className="text-[11px] text-slate-500">
                Validation complex entity order: binder = entity {effectiveBinderEntities.join(', ')}, target = entity {orderedTargetChains.length > 1 ? `${effectiveTargetStart}..${maxTargetEntity}` : effectiveTargetStart} (automatically remapped against assembled complex components on submission).
            </p>

            <OpenDDEDistanceConstraintsSection
                componentCount={effectiveComponentCount}
                distanceConstraint={value.distance_constraint}
                onDistanceConstraintChange={(next) => onChange({ distance_constraint: next })}
                disabled={disabled}
            />

            <OpenDDETfgGuidanceSection
                settings={tfgSettings}
                onSettingsChange={(next) =>
                    onChange({
                        opendde_use_tfg_guidance: next.opendde_use_tfg_guidance,
                        opendde_tfg_rigid: next.opendde_tfg_rigid,
                    })
                }
                componentCount={effectiveComponentCount}
                tfgConstraint={value.constraint}
                onTfgConstraintChange={(next) => onChange({ constraint: next })}
                disabled={disabled}
            />
        </div>
    );
};
