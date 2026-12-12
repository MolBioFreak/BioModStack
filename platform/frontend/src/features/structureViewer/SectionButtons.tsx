import type {
    StructureViewerQuickViewSpec,
    StructureViewerSectionId,
} from '../../components/structureViewerSemantics.js';

interface SectionButtonsProps {
    viewerSections: ReadonlyArray<{ id: StructureViewerSectionId; label: string }>;
    quickViewById: Map<string, StructureViewerQuickViewSpec>;
    isQuickViewActive: (quickView: StructureViewerQuickViewSpec) => boolean;
    applyQuickView: (quickView: StructureViewerQuickViewSpec) => void;
    compact?: boolean;
}

export function SectionButtons({
    viewerSections,
    quickViewById,
    isQuickViewActive,
    applyQuickView,
    compact = false,
}: SectionButtonsProps) {
    return (
        <div className={`flex flex-wrap gap-1 ${compact ? '' : 'mb-3'}`}>
            {viewerSections.map((section) => {
                const quickView = quickViewById.get(section.id);
                const active = quickView ? isQuickViewActive(quickView) : false;
                return (
                    <button
                        key={section.id}
                        type="button"
                        onClick={() => quickView && applyQuickView(quickView)}
                        disabled={!quickView}
                        className={`rounded border px-2 py-1 text-[10px] uppercase tracking-wider transition-colors ${active
                            ? 'border-blue-500/50 bg-blue-500/15 text-blue-200'
                            : 'border-slate-700/60 bg-slate-900/50 text-slate-400 hover:border-slate-600 hover:text-slate-200'
                        }`}
                    >
                        {section.label}
                    </button>
                );
            })}
        </div>
    );
}
