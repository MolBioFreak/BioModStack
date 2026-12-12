import type { MouseEvent as ReactMouseEvent } from 'react';
import ReferenceSelector, { type ReferenceStructure } from '../../components/ReferenceSelector';
import { StructureWorkbench } from '../../structureViewer/StructureWorkbench';
import type { ReferenceDockMode, ReferenceWindowState } from './types';

interface ReferenceDockWindowProps {
    referenceWindow: ReferenceWindowState;
    referenceDockMode: ReferenceDockMode;
    selectedReference: ReferenceStructure | null;
    selectedDesignId: string | null;
    metricWorkbenchOpen: boolean;
    bgSecondary: string;
    startReferenceDrag: (event: ReactMouseEvent<HTMLDivElement>) => void;
    startReferenceResize: (event: ReactMouseEvent<HTMLButtonElement>) => void;
    closeReferenceDock: () => void;
    showSelectedReference: (reference: ReferenceStructure) => void;
    setSelectedReference: (reference: ReferenceStructure | null) => void;
}

export function ReferenceDockWindow({
    referenceWindow,
    referenceDockMode,
    selectedReference,
    selectedDesignId,
    metricWorkbenchOpen,
    bgSecondary,
    startReferenceDrag,
    startReferenceResize,
    closeReferenceDock,
    showSelectedReference,
    setSelectedReference,
}: ReferenceDockWindowProps) {
    return (
        <div
            className="absolute z-30 rounded-xl border border-slate-700/70 bg-slate-950/92 shadow-2xl backdrop-blur-sm overflow-hidden"
            style={{
                left: referenceWindow.x,
                top: referenceWindow.y,
                width: referenceWindow.width,
                height: referenceWindow.height,
                maxWidth: 'calc(100% - 24px)',
                maxHeight: 'calc(100% - 24px)',
            }}
        >
            <div
                onMouseDown={startReferenceDrag}
                className="flex cursor-move items-center justify-between border-b border-slate-700/60 px-3 py-2"
            >
                <div className="min-w-0">
                    <div className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                        {referenceDockMode === 'viewer' ? 'Reference Structure' : 'Compare to Reference'}
                    </div>
                    <div className="truncate text-[11px] text-slate-300">
                        {selectedReference ? selectedReference.name : 'Select a crystal or prior design reference'}
                    </div>
                </div>
                <div className="flex items-center gap-2 pl-3">
                    <button
                        onClick={closeReferenceDock}
                        className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-700"
                    >
                        Close
                    </button>
                </div>
            </div>

            {referenceDockMode === 'viewer' && selectedReference ? (
                <div className="h-[calc(100%-45px)] p-2">
                    <StructureWorkbench
                        mode="compact"
                        structureUrl={selectedReference.url}
                        format={selectedReference.format}
                        alphafoldView={false}
                        showComplexWorkbench={false}
                        showM6Workbench
                        showMeasurements
                        showMetricWorkbench
                        showSequenceTrack={metricWorkbenchOpen}
                        height="100%"
                        backgroundColor={bgSecondary}
                        label={selectedReference.name}
                    />
                </div>
            ) : (
                <div className="h-[calc(100%-45px)] overflow-y-auto p-2">
                    <ReferenceSelector
                        selectedRef={selectedReference}
                        onSelect={(reference) => {
                            if (reference) {
                                showSelectedReference(reference);
                            } else {
                                setSelectedReference(null);
                            }
                        }}
                        currentDesignId={selectedDesignId || undefined}
                    />
                </div>
            )}

            <button
                onMouseDown={startReferenceResize}
                className="absolute bottom-2 right-2 h-5 w-5 cursor-se-resize rounded border border-slate-700/70 bg-slate-800/80 text-[10px] leading-none text-slate-400 hover:bg-slate-700"
                aria-label="Resize reference window"
                title="Resize"
            >
                ◢
            </button>
        </div>
    );
}
