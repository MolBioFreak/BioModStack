export interface AmpliconBindingMapProps {
    templateName: string;
    templateLength: number;
    circular?: boolean;
    forwardName: string;
    forwardLength: number;
    forwardTm?: number | null;
    forwardTailLength?: number;
    reverseName: string;
    reverseLength: number;
    reverseTm?: number | null;
    reverseTailLength?: number;
    ampliconStart: number;
    ampliconEnd: number;
    ampliconLength: number;
    wrapsOrigin?: boolean;
    offTargetCount?: number | null;
    unitLabel?: 'bp' | 'nt';
    ampliconName?: string;
}

function formatPrimerArrowLabel(name: string, length: number, tm: number | null | undefined, tailLength?: number): string {
    const parts = [`${length} nt`];
    if (typeof tm === 'number' && Number.isFinite(tm)) {
        parts.push(`Tm ${tm.toFixed(1)}°C`);
    }
    if (tailLength && tailLength > 0) {
        parts.push(`+${tailLength} tail`);
    }
    return `${name} (${parts.join(' · ')})`;
}

export function AmpliconBindingMap({
    templateName,
    templateLength,
    circular = false,
    forwardName,
    forwardLength,
    forwardTm,
    forwardTailLength = 0,
    reverseName,
    reverseLength,
    reverseTm,
    reverseTailLength = 0,
    ampliconStart,
    ampliconEnd,
    ampliconLength,
    wrapsOrigin = false,
    offTargetCount = null,
    unitLabel = 'bp',
    ampliconName,
}: AmpliconBindingMapProps) {
    const fwdLabel = formatPrimerArrowLabel(forwardName, forwardLength, forwardTm, forwardTailLength);
    const revLabel = formatPrimerArrowLabel(reverseName, reverseLength, reverseTm, reverseTailLength);
    const start1 = Math.max(1, ampliconStart + 1);
    const end1 = Math.max(start1, ampliconEnd);
    const compactName = ampliconName && ampliconName.length <= 16 ? ampliconName : 'Amplicon';
    const spanText = `${compactName} · ${ampliconLength.toLocaleString()} ${unitLabel} (${start1.toLocaleString()}..${end1.toLocaleString()}${wrapsOrigin ? ' · wraps' : ''})`;

    const offTargetBadge = offTargetCount === null || offTargetCount === undefined
        ? { text: 'Off-target unverified', cls: 'border-slate-600/80 bg-slate-800/80 text-slate-300' }
        : offTargetCount === 0
            ? { text: '0 Off-Target Sites', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' }
            : {
                text: `${offTargetCount} Off-Target Site${offTargetCount === 1 ? '' : 's'}`,
                cls: 'border-amber-500/50 bg-amber-500/15 text-amber-200',
            };

    return (
        <section
            data-amplicon-binding-map="true"
            aria-label="Active Amplicon Binding Map"
            className="space-y-2 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                    Active Amplicon Binding Map ({forwardName} / {reverseName})
                </h5>
                <div className="flex flex-wrap items-center gap-1.5">
                    <span className="rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] font-medium text-cyan-200">
                        Amplicon: {ampliconLength.toLocaleString()} {unitLabel}
                    </span>
                    <span className={`rounded-full border px-2 py-0.5 font-mono text-[11px] font-medium ${offTargetBadge.cls}`}>
                        {offTargetBadge.text}
                    </span>
                </div>
            </div>

            <div className="overflow-x-auto rounded-lg border border-slate-800 bg-[#070f1c]">
                <svg
                    role="img"
                    aria-label={`Amplicon binding map for ${forwardName} and ${reverseName}, ${ampliconLength} ${unitLabel}`}
                    viewBox="0 0 560 118"
                    className="block h-auto w-full min-w-[340px]"
                >
                    <title>{`${forwardName} / ${reverseName} amplicon (${ampliconLength} ${unitLabel})`}</title>

                    {/* Double-stranded template backbone */}
                    <line
                        x1="20"
                        y1="59"
                        x2="540"
                        y2="59"
                        stroke="#334155"
                        strokeWidth="3"
                        strokeLinecap="round"
                    />

                    {/* Highlighted amplicon span bar */}
                    <rect
                        x="94"
                        y="47"
                        width="372"
                        height="24"
                        rx="5"
                        fill="#0b3b42"
                        fillOpacity="0.72"
                        stroke="#2dd4bf"
                        strokeWidth="1.5"
                    />
                    <text
                        x="280"
                        y="63"
                        textAnchor="middle"
                        fill="#99f6e4"
                        fontSize="11"
                        fontFamily="monospace"
                        fontWeight="600"
                    >
                        {spanText.length > 52 ? `${spanText.slice(0, 51)}…` : spanText}
                    </text>

                    {/* Forward primer arrow (cyan, left -> right) */}
                    {forwardTailLength > 0 && (
                        <line
                            x1="68"
                            y1="28"
                            x2="94"
                            y2="35"
                            stroke="#fbbf24"
                            strokeWidth="2"
                            strokeDasharray="3 2"
                            strokeLinecap="round"
                        />
                    )}
                    <line
                        x1="94"
                        y1="35"
                        x2="178"
                        y2="35"
                        stroke="#38bdf8"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                    />
                    <polyline
                        points="170,29 180,35 170,41"
                        fill="none"
                        stroke="#38bdf8"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                    />
                    <text
                        x="94"
                        y="20"
                        textAnchor="start"
                        fill="#7dd3fc"
                        fontSize="10.5"
                        fontFamily="monospace"
                        fontWeight="600"
                    >
                        {fwdLabel}
                    </text>

                    {/* Reverse primer arrow (purple, right -> left) */}
                    {reverseTailLength > 0 && (
                        <line
                            x1="492"
                            y1="90"
                            x2="466"
                            y2="83"
                            stroke="#fbbf24"
                            strokeWidth="2"
                            strokeDasharray="3 2"
                            strokeLinecap="round"
                        />
                    )}
                    <line
                        x1="466"
                        y1="83"
                        x2="382"
                        y2="83"
                        stroke="#c084fc"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                    />
                    <polyline
                        points="390,77 380,83 390,89"
                        fill="none"
                        stroke="#c084fc"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                    />
                    <text
                        x="466"
                        y="104"
                        textAnchor="end"
                        fill="#d8b4fe"
                        fontSize="10.5"
                        fontFamily="monospace"
                        fontWeight="600"
                    >
                        {revLabel}
                    </text>

                    {/* Subtle template metadata on bottom left */}
                    <text
                        x="20"
                        y="106"
                        textAnchor="start"
                        fill="#64748b"
                        fontSize="9.5"
                        fontFamily="monospace"
                    >
                        {`${templateName.length > 18 ? `${templateName.slice(0, 17)}…` : templateName} · ${templateLength.toLocaleString()} ${unitLabel}${circular ? ' · circular' : ''}`}
                    </text>
                </svg>
            </div>
        </section>
    );
}

export default AmpliconBindingMap;
