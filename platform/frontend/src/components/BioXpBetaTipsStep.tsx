import { useContext, useState } from 'react';
import { api } from '../lib/api';
import { bioXpErrorText, type BioXpOperatorJsonSchema as Schema, type BioXpTipTraysV1 } from '../lib/bioxpClient';
import { methodTipPolicySchema } from '../lib/bioxpMethodEditorSchema';
import type { MethodCompile, MethodValue } from '../lib/bioxpMethods';
import { deckResources } from '../lib/bioxpWorkflowDeck';
import type { WorkflowDeckPlan, WorkflowTipRack } from '../lib/bioxpWorkflowPlan';
import { MethodFields, object } from './BioXpMethodFields';
import { BioXpTipGrid } from './BioXpWellGrid';
import { BioXpWorkflowProfilesContext } from './BioXpWorkflowProfiles';

export const TIP_TRAYS = [1, 2, 3, 4] as const;
export type TipTrayNumber = typeof TIP_TRAYS[number];

const SELECTABLE_TIP_TYPES = ['T10', 'T50', 'T200'] as const;
const TIP_POLICY_MODES = [
    { value: '', label: 'Method default' },
    { value: 'manual', label: 'Manual (explicit steps)' },
    { value: 'per_transfer', label: 'New tips per transfer' },
    { value: 'per_source', label: 'Reuse per source' },
    { value: 'per_step', label: 'New tips per step' },
] as const;

const tipTypeForProfile = (id: string): WorkflowTipRack['tip_type'] =>
    SELECTABLE_TIP_TYPES.find(t => id.endsWith(`-${t}`)) ?? null;

const tipTypeLabel = (tipType: WorkflowTipRack['tip_type'] | undefined): string => {
    if (!tipType) return 'Unset';
    if (tipType === 'T201') return 'Unknown';
    return `${tipType.slice(1)} µL`;
};

const rackWells = (tray: TipTrayNumber): string[] =>
    deckResources.find(r => r.tipTray === tray)?.wells ?? [];

const presentWellsForRack = (tray: TipTrayNumber, rack?: WorkflowTipRack): string[] => {
    if (!rack) return [];
    const all = rackWells(tray);
    if (rack.tips === 'full') return all;
    if (rack.tips === 'empty') return [];
    const available = Array.isArray(rack.tips?.available) ? rack.tips.available : [];
    return all.filter(w => available.includes(w));
};

const updateRackInPlan = (
    plan: WorkflowDeckPlan,
    tray: TipTrayNumber,
    next: Partial<WorkflowTipRack> | null,
): WorkflowDeckPlan => {
    const racks = plan.tip_racks ?? [];
    const existing = racks.find(r => r.tray === tray);
    const updated = next === null
        ? racks.filter(r => r.tray !== tray)
        : [
            ...racks.filter(r => r.tray !== tray),
            { tips: 'full' as const, ...existing, ...next, tray },
        ].sort((a, b) => a.tray - b.tray);
    return { ...plan, tip_racks: updated };
};

const decimal = (value: unknown): number | null => {
    const n = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN;
    return Number.isFinite(n) ? n : null;
};

export interface BioXpBetaTipsStepProps {
    method: MethodValue;
    plan: WorkflowDeckPlan;
    selectedTray: TipTrayNumber;
    onSelectTray: (tray: TipTrayNumber) => void;
    onPlanChange: (plan: WorkflowDeckPlan) => void;
    onMethodChange: (method: MethodValue) => void;
    generation: number;
    preview?: MethodCompile;
    rootSchema?: Schema;
}

/** Left pane of Beta UI "2 Tips" step: rack cards, tip reuse policy, and compiled tip usage summary. */
export function BioXpBetaTipsStep({
    method,
    plan,
    selectedTray,
    onSelectTray,
    onPlanChange,
    onMethodChange,
    generation,
    preview,
    rootSchema,
}: BioXpBetaTipsStepProps) {
    const library = useContext(BioXpWorkflowProfilesContext);
    const [copyNote, setCopyNote] = useState('');
    const [copying, setCopying] = useState(false);

    const racks = plan.tip_racks ?? [];
    const tipPolicy = object(method.tip_policy);
    const policyMode = typeof tipPolicy.mode === 'string' ? tipPolicy.mode : '';
    const policyProfileId = typeof tipPolicy.profile_id === 'string' ? tipPolicy.profile_id : '';
    const published = (library?.profiles ?? []).filter(p => typeof p.id === 'string');
    const tipProfiles = published.filter(p => Object.hasOwn(p, 'source_variants') || tipTypeForProfile(String(p.id)) !== null);
    const tipPolicySchema = rootSchema?.properties?.tip_policy ?? methodTipPolicySchema;

    const updateTipPolicy = (patch: Record<string, unknown>) => {
        const next: MethodValue = { ...tipPolicy };
        for (const [key, value] of Object.entries(patch)) {
            if (value === undefined || value === '') delete next[key];
            else next[key] = value;
        }
        const nextMethod: MethodValue = { ...method };
        if (Object.keys(next).length > 0) nextMethod.tip_policy = next;
        else delete nextMethod.tip_policy;
        onMethodChange(nextMethod);
    };

    const copyAllFromRobot = async () => {
        setCopyNote('');
        setCopying(true);
        try {
            const rows = (await api.get<BioXpTipTraysV1>('/api/bioxp/operator-controls/tip-trays')).data.trays;
            let nextRacks = racks;
            let copied = 0;
            for (const tray of TIP_TRAYS) {
                const row = rows.find(r => r.tray === tray);
                const wells = rackWells(tray);
                if (!row || !Array.isArray(row.occupancy) || row.occupancy.length !== 96 || wells.length !== 96) continue;
                const present = wells.filter((_, i) => row.occupancy![i]);
                const tips: WorkflowTipRack['tips'] = present.length === 96 ? 'full' : present.length === 0 ? 'empty' : { available: present };
                nextRacks = [...nextRacks.filter(r => r.tray !== tray), { ...nextRacks.find(r => r.tray === tray), tray, tips }];
                copied++;
            }
            if (copied) onPlanChange({ ...plan, tip_racks: [...nextRacks].sort((a, b) => a.tray - b.tray) });
            setCopyNote(copied ? `Copied ${copied} of 4 racks from robot. Tip types unchanged.` : 'Robot has no recorded tip racks.');
        } catch (cause) {
            setCopyNote(`Robot record unavailable: ${bioXpErrorText(cause)}`);
        } finally {
            setCopying(false);
        }
    };

    // Live tip consumption summary from compiled simulation when available.
    const simulation = object(preview?.simulation);
    const simState = object(simulation.state);
    const simInitial = object(simulation.initial_state);
    const compiledRacks = Object.entries(object(simState.tip_rack_summary)).map(([tray, raw]) => {
        const summary = object(raw);
        const start = object(object(simInitial.tip_racks)[tray]);
        const before = Array.isArray(start.occupancy) ? start.occupancy.filter(Boolean).length : null;
        const left = decimal(summary.tips_remaining);
        return { tray, left, used: before !== null && left !== null ? before - left : null };
    });

    const offline = generation <= 0;

    return (
        <section aria-label="Tips and loading setup" className="bx-beta-tips-left">
            <header>
                <b>Tip racks</b>
                <button
                    type="button"
                    disabled={offline || copying}
                    title={offline ? 'Connect to the robot first.' : 'Copy all 4 tip rack occupancy records from the robot'}
                    onClick={() => void copyAllFromRobot()}
                >
                    {copying ? 'Copying…' : 'Copy all racks from robot'}
                </button>
            </header>
            {copyNote && <p role="status" className="bx-beta-tips-note">{copyNote}</p>}

            <div className="bx-beta-rack-list" role="list" aria-label="Tip racks 1 to 4">
                {TIP_TRAYS.map(tray => {
                    const rack = racks.find(r => r.tray === tray);
                    const count = rack ? presentWellsForRack(tray, rack).length : null;
                    const selectValue = !rack ? '' : rack.tips === 'empty' && !rack.tip_type ? '__empty' : rack.tip_type ?? '';
                    const active = selectedTray === tray;
                    return (
                        <div
                            key={tray}
                            role="listitem"
                            className={`bx-beta-rack-card${active ? ' is-selected' : ''}`}
                            data-beta-rack={tray}
                        >
                            <button
                                type="button"
                                className="bx-beta-rack-select"
                                aria-pressed={active}
                                onClick={() => onSelectTray(tray)}
                            >
                                <strong>Tip rack {tray}</strong>
                                <span className={`bx-beta-rack-count${count === 0 ? ' is-empty' : count === null ? ' is-unset' : ''}`}>
                                    {count === null ? 'Not set' : `${count}/96`}
                                </span>
                            </button>
                            <div className="bx-beta-rack-controls">
                                <label>
                                    <span>Type</span>
                                    <select
                                        aria-label={`Tip rack ${tray} tip size`}
                                        value={selectValue}
                                        onChange={e => {
                                            const value = e.target.value;
                                            onSelectTray(tray);
                                            if (value === 'T201') return;
                                            if (value === '__empty') {
                                                onPlanChange(updateRackInPlan(plan, tray, { tips: 'empty', tip_type: null }));
                                            } else if (value === '') {
                                                onPlanChange(updateRackInPlan(plan, tray, { tip_type: null }));
                                            } else {
                                                const tipType = value as WorkflowTipRack['tip_type'];
                                                const nextTips = !rack || rack.tips === 'empty' ? 'full' : rack.tips;
                                                onPlanChange(updateRackInPlan(plan, tray, { tip_type: tipType, tips: nextTips }));
                                            }
                                        }}
                                    >
                                        <option value="">Not set</option>
                                        {rack?.tip_type === 'T201' && <option value="T201" disabled>Unknown</option>}
                                        {SELECTABLE_TIP_TYPES.map(t => (
                                            <option key={t} value={t}>{`${t.slice(1)} µL`}</option>
                                        ))}
                                        <option value="__empty">Empty</option>
                                    </select>
                                </label>
                            </div>
                        </div>
                    );
                })}
            </div>

            <section aria-label="Tip loading and reuse policy" className="bx-beta-tip-policy">
                <h4>Tip loading &amp; reuse policy</h4>
                <label>
                    <span>Reuse mode</span>
                    <select
                        aria-label="Tip reuse policy"
                        value={policyMode}
                        onChange={e => updateTipPolicy({ mode: e.target.value })}
                    >
                        {TIP_POLICY_MODES.map(opt => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                    </select>
                </label>
                <label>
                    <span>Default tip profile</span>
                    {tipProfiles.length > 0 ? (
                        <select
                            aria-label="Tip policy profile"
                            value={policyProfileId}
                            onChange={e => {
                                const id = e.target.value;
                                const match = tipProfiles.find(p => String(p.id) === id);
                                if (match) library?.pin(match);
                                updateTipPolicy({ profile_id: id });
                            }}
                        >
                            <option value="">Not pinned</option>
                            {policyProfileId && !tipProfiles.some(p => String(p.id) === policyProfileId) && (
                                <option value={policyProfileId}>{policyProfileId}</option>
                            )}
                            {tipProfiles.map(p => (
                                <option key={String(p.id)} value={String(p.id)}>{String(p.name || p.label || p.id)}</option>
                            ))}
                        </select>
                    ) : (
                        <input
                            aria-label="Tip policy profile"
                            placeholder="Optional profile ID"
                            value={policyProfileId}
                            onChange={e => updateTipPolicy({ profile_id: e.target.value })}
                        />
                    )}
                </label>
                <details className="bx-beta-tip-policy-advanced">
                    <summary>Pickup &amp; eject overrides</summary>
                    <MethodFields
                        label="Tip policy"
                        schema={tipPolicySchema}
                        rootSchema={rootSchema}
                        value={method.tip_policy}
                        onChange={value => onMethodChange({ ...method, tip_policy: value })}
                    />
                </details>
            </section>

            <section aria-label="Compiled tip usage summary" className="bx-beta-tip-usage">
                <h4>Planned tip usage</h4>
                {compiledRacks.length > 0 ? (
                    <ul>
                        {compiledRacks.map(r => (
                            <li key={r.tray}>
                                <span>Rack {r.tray}</span>
                                <b>{r.used ?? '?'} used</b>
                                <small>{r.left ?? '?'} left</small>
                            </li>
                        ))}
                    </ul>
                ) : (
                    <p className="bx-beta-muted">
                        {racks.length > 0
                            ? `${racks.reduce((sum, r) => sum + presentWellsForRack(r.tray, r).length, 0)} starting tips configured. Add transfer steps to preview consumption.`
                            : 'Configure tip racks above or copy them from the robot.'}
                    </p>
                )}
            </section>
        </section>
    );
}

export interface BioXpBetaTipRackPanelProps {
    plan: WorkflowDeckPlan;
    tray: TipTrayNumber;
    onPlanChange: (plan: WorkflowDeckPlan) => void;
    generation: number;
}

/** Right pane of Beta UI "2 Tips" step: interactive 96-well BioXpTipGrid for the selected rack. */
export function BioXpBetaTipRackPanel({ plan, tray, onPlanChange, generation }: BioXpBetaTipRackPanelProps) {
    const library = useContext(BioXpWorkflowProfilesContext);
    const [copyNote, setCopyNote] = useState('');
    const racks = plan.tip_racks ?? [];
    const rack = racks.find(r => r.tray === tray);
    const all = rackWells(tray);
    const present = presentWellsForRack(tray, rack);

    const paint = (next: string[]) => {
        const tips: WorkflowTipRack['tips'] = next.length === all.length
            ? 'full'
            : next.length === 0
                ? 'empty'
                : { available: next };
        onPlanChange(updateRackInPlan(plan, tray, { tips }));
    };

    const copySingleRack = async () => {
        setCopyNote('');
        try {
            const row = (await api.get<BioXpTipTraysV1>('/api/bioxp/operator-controls/tip-trays')).data.trays.find(r => r.tray === tray);
            if (!row || !Array.isArray(row.occupancy) || row.occupancy.length !== 96) {
                setCopyNote('The robot has no tip record for this rack.');
                return;
            }
            paint(all.filter((_, i) => row.occupancy![i]));
            setCopyNote(`Copied ${row.occupancy.filter(Boolean).length}/96 tips from robot.`);
        } catch (cause) {
            setCopyNote(`Robot record unavailable: ${bioXpErrorText(cause)}`);
        }
    };

    const published = (library?.profiles ?? []).filter(p => typeof p.id === 'string');
    const tipProfiles = published.filter(p => Object.hasOwn(p, 'source_variants') || tipTypeForProfile(String(p.id)) !== null);
    const volume = (p: { id?: unknown }) => Number(/(\d+)\s*$/.exec(String(p.id))?.[1] ?? Infinity);
    const profiles = tipProfiles.length ? [...tipProfiles].sort((a, b) => volume(a) - volume(b)) : published;

    return (
        <section aria-label={`Tip rack ${tray} editor`} className="bx-beta-rack-editor">
            <header>
                <div>
                    <b>Tip rack {tray}</b>
                    <small>{rack ? `${present.length}/96 loaded · ${tipTypeLabel(rack.tip_type)}` : 'Not configured'}</small>
                </div>
                <div className="bx-beta-rack-quick" role="group" aria-label={`Tip rack ${tray} quick fill`}>
                    <button
                        type="button"
                        aria-pressed={rack?.tips === 'full'}
                        onClick={() => onPlanChange(updateRackInPlan(plan, tray, { tips: 'full' }))}
                    >
                        Full 96
                    </button>
                    <button
                        type="button"
                        aria-pressed={rack?.tips === 'empty'}
                        onClick={() => onPlanChange(updateRackInPlan(plan, tray, { tips: 'empty' }))}
                    >
                        Empty
                    </button>
                    {rack && (
                        <button type="button" onClick={() => onPlanChange(updateRackInPlan(plan, tray, null))}>
                            Clear
                        </button>
                    )}
                </div>
            </header>

            <div className="bx-beta-rack-editor-body">
                <BioXpTipGrid key={tray} label={`Tip rack ${tray} wells`} wells={present} onChange={paint} />

                <div className="bx-beta-rack-meta">
                    <label>
                        <span>Tip type</span>
                        <select
                            aria-label={`Tip rack ${tray} tip type`}
                            value={rack?.tip_type ?? ''}
                            onChange={e => {
                                if (e.target.value === 'T201') return;
                                onPlanChange(updateRackInPlan(plan, tray, {
                                    tip_type: (e.target.value || null) as WorkflowTipRack['tip_type'],
                                    tips: rack?.tips ?? 'full',
                                }));
                            }}
                        >
                            <option value="">Not set</option>
                            {rack?.tip_type === 'T201' && <option value="T201" disabled>Unknown</option>}
                            {SELECTABLE_TIP_TYPES.map(t => (
                                <option key={t} value={t}>{`${t.slice(1)} µL`}</option>
                            ))}
                        </select>
                    </label>
                    {generation > 0 && (
                        <button type="button" onClick={() => void copySingleRack()}>
                            Copy rack {tray} from robot
                        </button>
                    )}
                </div>
                {copyNote && <p role="status" className="bx-beta-tips-note">{copyNote}</p>}

                {profiles.length > 0 && (
                    <div className="bx-beta-rack-profiles" aria-label="Assign rack profile">
                        <h5>Rack tip profile</h5>
                        <div>
                            {profiles.map(profile => (
                                <button
                                    type="button"
                                    key={String(profile.id)}
                                    aria-pressed={rack?.profile_id === profile.id}
                                    onClick={() => {
                                        library?.pin(profile);
                                        const tipType = tipTypeForProfile(String(profile.id));
                                        onPlanChange(updateRackInPlan(plan, tray, {
                                            profile_id: String(profile.id),
                                            ...(tipType ? { tip_type: tipType } : {}),
                                        }));
                                    }}
                                >
                                    {String(profile.name || profile.label || profile.id)}
                                </button>
                            ))}
                        </div>
                    </div>
                )}
            </div>
        </section>
    );
}
