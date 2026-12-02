import {
    OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    type OpenDDEDistanceConstraint,
    type OpenDDEDistanceSelector,
    type OpenDDEPairConstraint,
    type OpenDDESiteConstraint,
} from '../chemistryModel/types';
import { formatPositionList, parsePositionList } from '../chemistryModel/hydrationAndSerializers';
import {
    addButtonClass,
    detailsClass,
    fieldsetClass,
    hintClass,
    inputClass,
    labelClass,
    legendClass,
    removeButtonClass,
    summaryClass,
} from './styles';

function DistanceSelectorList({
    labelPrefix,
    selectors,
    onChange,
    disabled,
}: {
    labelPrefix: string;
    selectors: OpenDDEDistanceSelector[];
    onChange: (next: OpenDDEDistanceSelector[]) => void;
    disabled?: boolean;
}) {
    const update = (index: number, patch: Partial<OpenDDEDistanceSelector>) => {
        onChange(selectors.map((item, i) => (i === index ? { ...item, ...patch } : item)));
    };
    return (
        <div className="space-y-2">
            {selectors.map((selector, index) => (
                <div key={index} className="grid grid-cols-1 gap-2 sm:grid-cols-4 items-end">
                    <label className={labelClass}>
                        Entity (1-based)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} entity`}
                            type="number"
                            min={1}
                            className={inputClass}
                            value={selector.entity ?? ''}
                            disabled={disabled}
                            onChange={(e) => update(index, { entity: e.target.value === '' ? undefined : Number(e.target.value) })}
                        />
                    </label>
                    <label className={labelClass}>
                        Copy (optional)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} copy`}
                            type="number"
                            min={1}
                            className={inputClass}
                            value={selector.copy ?? ''}
                            disabled={disabled}
                            onChange={(e) => update(index, { copy: e.target.value === '' ? undefined : Number(e.target.value) })}
                        />
                    </label>
                    <label className={labelClass}>
                        Positions (blank = whole entity)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} positions`}
                            type="text"
                            placeholder="e.g. 69, 72"
                            className={inputClass}
                            value={formatPositionList(selector.positions)}
                            disabled={disabled}
                            onChange={(e) => update(index, { positions: parsePositionList(e.target.value) })}
                        />
                    </label>
                    <div>
                        <button
                            type="button"
                            className={removeButtonClass}
                            disabled={disabled}
                            onClick={() => onChange(selectors.filter((_, i) => i !== index))}
                        >
                            Remove {labelPrefix} {index + 1}
                        </button>
                    </div>
                </div>
            ))}
            <button
                type="button"
                className={addButtonClass}
                disabled={disabled}
                onClick={() => onChange([...selectors, { entity: 1 }])}
            >
                Add {labelPrefix}
            </button>
        </div>
    );
}

interface OpenDDEDistanceConstraintsSectionProps {
    componentCount: number;
    distanceConstraint?: OpenDDEDistanceConstraint;
    onDistanceConstraintChange: (next: OpenDDEDistanceConstraint | undefined) => void;
    disabled?: boolean;
}

export function OpenDDEDistanceConstraintsSection({
    componentCount,
    distanceConstraint,
    onDistanceConstraintChange,
    disabled = false,
}: OpenDDEDistanceConstraintsSectionProps) {
    const siteConstraints = distanceConstraint?.site ?? [];
    const pairConstraints = distanceConstraint?.pair ?? [];
    const totalDistanceConstraints = siteConstraints.length + pairConstraints.length;

    const updateSites = (site: OpenDDESiteConstraint[]) => {
        const next: OpenDDEDistanceConstraint = { ...distanceConstraint, site };
        if (site.length === 0 && pairConstraints.length === 0) {
            onDistanceConstraintChange(undefined);
        } else {
            onDistanceConstraintChange(next);
        }
    };

    const updatePairs = (pair: OpenDDEPairConstraint[]) => {
        const next: OpenDDEDistanceConstraint = { ...distanceConstraint, pair };
        if (siteConstraints.length === 0 && pair.length === 0) {
            onDistanceConstraintChange(undefined);
        } else {
            onDistanceConstraintChange(next);
        }
    };

    return (
        <details className={detailsClass} data-opendde-section="distance-constraint">
            <summary className={summaryClass}>
                Distance Constraints — Trunk Embedder ({totalDistanceConstraints} active · site &amp; pair up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å)
            </summary>
            <p className={hintClass}>
                Conditions the OpenDDE v2 trunk pair representation directly (no extra CLI flag). Distances are measured in Å between representative atoms up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å (6–12 Å trained range).
            </p>

            <div className="space-y-3">
                <h4 className="text-xs font-semibold text-slate-200">Site Constraints (epitope / pocket)</h4>
                {siteConstraints.map((entry, index) => (
                    <fieldset key={index} className={fieldsetClass}>
                        <legend className={legendClass}>Site constraint {index + 1}</legend>
                        <div className="space-y-2">
                            <p className="text-[11px] font-medium text-slate-300">Source selectors (binder / partner)</p>
                            <DistanceSelectorList
                                labelPrefix={`OpenDDE site ${index + 1} source`}
                                selectors={entry.source}
                                disabled={disabled}
                                onChange={(source) => updateSites(siteConstraints.map((item, i) => (i === index ? { ...item, source } : item)))}
                            />
                        </div>
                        <div className="space-y-2">
                            <p className="text-[11px] font-medium text-slate-300">Site selectors (target epitope / pocket residues)</p>
                            <DistanceSelectorList
                                labelPrefix={`OpenDDE site ${index + 1} site`}
                                selectors={entry.site}
                                disabled={disabled}
                                onChange={(site) => updateSites(siteConstraints.map((item, i) => (i === index ? { ...item, site } : item)))}
                            />
                        </div>
                        <div className="flex flex-wrap items-end justify-between gap-3">
                            <label className={`${labelClass} max-w-xs`}>
                                Max distance (Å, up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM})
                                <input
                                    aria-label={`OpenDDE site ${index + 1} max distance`}
                                    type="number"
                                    min={0.1}
                                    max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                    step="any"
                                    className={inputClass}
                                    value={entry.max_distance ?? ''}
                                    disabled={disabled}
                                    onChange={(e) =>
                                        updateSites(
                                            siteConstraints.map((item, i) =>
                                                i === index
                                                    ? { ...item, max_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                    : item,
                                            ),
                                        )
                                    }
                                />
                            </label>
                            <button
                                type="button"
                                className={removeButtonClass}
                                disabled={disabled}
                                onClick={() => updateSites(siteConstraints.filter((_, i) => i !== index))}
                            >
                                Remove site constraint {index + 1}
                            </button>
                        </div>
                    </fieldset>
                ))}
                <button
                    type="button"
                    className={addButtonClass}
                    disabled={disabled}
                    onClick={() =>
                        updateSites([
                            ...siteConstraints,
                            {
                                source: [{ entity: Math.min(2, Math.max(1, componentCount)) }],
                                site: [{ entity: 1, positions: [1] }],
                                max_distance: 8,
                            },
                        ])
                    }
                >
                    Add site constraint
                </button>
            </div>

            <div className="space-y-3 pt-2 border-t border-slate-800">
                <h4 className="text-xs font-semibold text-slate-200">Pair Constraints (residue-residue / residue-ligand)</h4>
                {pairConstraints.map((entry, index) => (
                    <fieldset key={index} className={fieldsetClass}>
                        <legend className={legendClass}>Pair constraint {index + 1}</legend>
                        <div className="space-y-2">
                            <p className="text-[11px] font-medium text-slate-300">Left selectors</p>
                            <DistanceSelectorList
                                labelPrefix={`OpenDDE pair ${index + 1} left`}
                                selectors={entry.left}
                                disabled={disabled}
                                onChange={(left) => updatePairs(pairConstraints.map((item, i) => (i === index ? { ...item, left } : item)))}
                            />
                        </div>
                        <div className="space-y-2">
                            <p className="text-[11px] font-medium text-slate-300">Right selectors</p>
                            <DistanceSelectorList
                                labelPrefix={`OpenDDE pair ${index + 1} right`}
                                selectors={entry.right}
                                disabled={disabled}
                                onChange={(right) => updatePairs(pairConstraints.map((item, i) => (i === index ? { ...item, right } : item)))}
                            />
                        </div>
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 items-end">
                            <label className={labelClass}>
                                Min distance (Å, optional)
                                <input
                                    aria-label={`OpenDDE pair ${index + 1} min distance`}
                                    type="number"
                                    min={0}
                                    max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                    step="any"
                                    className={inputClass}
                                    value={entry.min_distance ?? ''}
                                    disabled={disabled}
                                    onChange={(e) =>
                                        updatePairs(
                                            pairConstraints.map((item, i) =>
                                                i === index
                                                    ? { ...item, min_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                    : item,
                                            ),
                                        )
                                    }
                                />
                            </label>
                            <label className={labelClass}>
                                Max distance (Å, up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM})
                                <input
                                    aria-label={`OpenDDE pair ${index + 1} max distance`}
                                    type="number"
                                    min={0.1}
                                    max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                    step="any"
                                    className={inputClass}
                                    value={entry.max_distance ?? ''}
                                    disabled={disabled}
                                    onChange={(e) =>
                                        updatePairs(
                                            pairConstraints.map((item, i) =>
                                                i === index
                                                    ? { ...item, max_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                    : item,
                                            ),
                                        )
                                    }
                                />
                            </label>
                            <div>
                                <button
                                    type="button"
                                    className={removeButtonClass}
                                    disabled={disabled}
                                    onClick={() => updatePairs(pairConstraints.filter((_, i) => i !== index))}
                                >
                                    Remove pair constraint {index + 1}
                                </button>
                            </div>
                        </div>
                    </fieldset>
                ))}
                <button
                    type="button"
                    className={addButtonClass}
                    disabled={disabled}
                    onClick={() =>
                        updatePairs([
                            ...pairConstraints,
                            {
                                left: [{ entity: 1, positions: [1] }],
                                right: [{ entity: Math.min(2, Math.max(1, componentCount)) }],
                                max_distance: 12,
                            },
                        ])
                    }
                >
                    Add pair constraint
                </button>
            </div>
        </details>
    );
}
