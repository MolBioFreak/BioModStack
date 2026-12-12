import React from 'react';
import { initialRoundSteps } from '../../lib/binderShell';
import { initialInvocationSteps, themedMutedInsetStyle, themedPanelStyle, themedSelectedStyle, themedTagStyle } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface WorkflowPipelineSummaryProps {
    controller: AntibodyDenovoController;
}

export const WorkflowPipelineSummary = ({ controller }: WorkflowPipelineSummaryProps) => {
    const {
        roundDraft, initialInvocationDraft, legacyBinderRoundMode, deNovoGenerator, sectionHidden, interactiveWorkflow, interactiveGateStage,
        structureValidator, effectiveSeqDesigner, effectivePpiFlowStageMode, runPpiFlowBackboneRefine, runPpiFlowMaturation,
        anyPpiFlowStageEnabled, effectiveRunStructureValidation, effectiveUseAntiberty, effectiveRunFrustratometer,
    } = controller;
    const {
        isRefinementMode, refinementParentJobId, refinementSavedFilterSetName, refinementSavedFilterSetCreatedLabel, refinementSourceSortField,
        refinementSourceSortDir, refinementSourceVisibleCount, refinementSourceTotalCount, refinementInputCount, refinementSourceLabel,
        useManualMutagenesis,
    } = controller.refinement;
    return (
        <>
        {isRefinementMode && (
            <div
                className="mb-6 rounded-lg border p-4 animate-in fade-in slide-in-from-top-4"
                style={themedTagStyle('var(--accent-primary)')}
            >
                <div className="flex items-center gap-2 mb-2">
                    <svg className="w-5 h-5 text-[var(--accent-primary)]" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 10V3L4 14h7v7l9-11h-7z" />
                    </svg>
                    <h3 className="text-sm font-semibold text-[var(--text-primary)]">Pipeline source set locked</h3>
                </div>
                <p className="max-w-3xl text-xs leading-relaxed text-[var(--text-secondary)]">
                    You arrived here from an active interactive job (<code>{refinementParentJobId}</code>). The pipeline input set is locked to {refinementSavedFilterSetName ? `saved dataset '${refinementSavedFilterSetName}'` : 'the selected structures'}. Configure exactly how you want these {refinementInputCount} outputs to move through antibody refinement below.
                </p>
                <p className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
                    Source set: <span className="font-medium text-[var(--text-primary)]">{refinementSourceLabel}</span>
                    {refinementSavedFilterSetName ? ` • frozen dataset membership` : ''}
                    {refinementSavedFilterSetCreatedLabel ? ` • saved ${refinementSavedFilterSetCreatedLabel}` : ''}
                    {typeof refinementSourceVisibleCount === 'number' ? ` • ${refinementSourceVisibleCount} visible when launched` : ''}
                    {typeof refinementSourceTotalCount === 'number' ? ` • ${refinementSourceTotalCount} total after filters` : ''}
                    {refinementSourceSortField ? ` • sorted by ${refinementSourceSortField} ${refinementSourceSortDir || 'asc'}` : ''}
                </p>
            </div>
        )}

        <div hidden={sectionHidden('generation')}>
        {/* Pipeline Visualization */}
        <div className="mb-6 rounded-lg border p-4" style={themedPanelStyle}>
            <div className="flex items-start justify-between gap-4 mb-3">
                <div>
                    <h3 className="text-sm font-medium text-[var(--text-primary)]">Workflow Pipeline</h3>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">
                        {isRefinementMode
                            ? 'Selected outputs are re-queued through antibody refinement. Choose which stages to rerun below.'
                            : deNovoGenerator === 'ppiflow'
                                ? 'Initial PPIFlow pass; refinement opens from shortlisted outputs.'
                            : deNovoGenerator === 'boltzgen'
                                ? 'Initial BoltzGen pass; refinement opens from shortlisted outputs.'
                                : (legacyBinderRoundMode ? roundDraft.binder_round.enabled : initialInvocationDraft.enabled) ? 'Initial generation followed by configured post-generation operations.' : 'Initial generation only; optional post-generation operations are off.'}
                    </p>
                </div>
                <div className="flex flex-wrap justify-end gap-2 text-[11px]">
                    {isRefinementMode && <span className="rounded-full border px-2.5 py-1" style={themedMutedInsetStyle}>
                        Validator: <span className="font-medium text-[var(--accent-primary)]">{structureValidator === 'protenix' ? 'Protenix' : structureValidator === 'opendde' ? 'OpenDDE v2' : structureValidator === 'esmfold2' ? 'ESMFold2' : 'Boltz2'}</span>
                    </span>}
                    {interactiveWorkflow && (
                        <span className="rounded-full border px-2.5 py-1" style={themedTagStyle('var(--warning)')}>
                            Review Gate: {deNovoGenerator === 'boltzgen' && !isRefinementMode
                                ? 'After BoltzGen'
                                : deNovoGenerator === 'ppiflow' && !isRefinementMode
                                    ? 'After PPIFlow'
                                : interactiveGateStage === 'post_structure_validation'
                                ? 'After validation'
                                : interactiveGateStage === 'post_caliby'
                                    ? 'After Caliby'
                                    : interactiveGateStage === 'post_fampnn'
                                        ? 'After FAMPNN'
                                        : 'After backbone generation'}
                        </span>
                    )}
                </div>
            </div>
            <div className="flex flex-wrap items-stretch gap-2">
                {(() => {
                    const steps: Array<{ title: string; detail: string; accent?: string; muted?: boolean; optional?: boolean }> = !isRefinementMode
                        ? (legacyBinderRoundMode
                            ? initialRoundSteps(deNovoGenerator, roundDraft.binder_round)
                            : initialInvocationSteps(deNovoGenerator, initialInvocationDraft))
                        : [
                        {
                            title: isRefinementMode ? 'Selected Inputs' : (deNovoGenerator === 'boltzgen' ? 'BoltzGen' : deNovoGenerator === 'ppiflow' ? 'PPIFlow Seeded' : 'Backbone Generator'),
                            detail: isRefinementMode
                                ? 'Reuse selected backbones or re-screen inputs'
                                : deNovoGenerator === 'boltzgen'
                                    ? 'All-atom nanobody generation'
                                    : deNovoGenerator === 'ppiflow'
                                        ? 'Seeded backbone generation'
                                    : 'Generate backbone ensemble',
                            accent: 'var(--success)',
                        },
                        {
                            title: effectiveSeqDesigner === 'none' ? 'Sequence Design' : effectiveSeqDesigner.toUpperCase(),
                            detail: effectiveSeqDesigner === 'none' ? 'Hidden for the initial generator pass' : 'Sequence redesign + filter',
                            accent: effectiveSeqDesigner === 'none' ? undefined : 'var(--link)',
                            muted: effectiveSeqDesigner === 'none',
                            optional: true,
                        },
                        {
                            title: 'PPIFlow',
                            detail: !anyPpiFlowStageEnabled
                                ? 'Hidden until enabled'
                                : runPpiFlowBackboneRefine && runPpiFlowMaturation
                                    ? 'Backbone refinement + post-FA-MPNN maturation'
                                    : runPpiFlowBackboneRefine
                                        ? (effectivePpiFlowStageMode === 'post_ppiflow' ? 'Backbone reattempt from PPIFlow outputs' : 'Pre-sequence backbone refinement')
                                        : 'Maturation after FA-MPNN',
                            accent: anyPpiFlowStageEnabled ? 'var(--accent-secondary)' : undefined,
                            muted: !anyPpiFlowStageEnabled,
                            optional: true,
                        },
                        {
                            title: structureValidator === 'protenix' ? 'Protenix' : structureValidator === 'opendde' ? 'OpenDDE v2' : structureValidator === 'esmfold2' ? 'ESMFold2' : 'Boltz2',
                            detail: effectiveRunStructureValidation ? 'Structure validation' : 'Hidden until enabled',
                            accent: effectiveRunStructureValidation ? 'var(--accent-primary)' : undefined,
                            muted: !effectiveRunStructureValidation,
                            optional: true,
                        },
                    ];

                    return steps.map((step, idx) => (
                        <React.Fragment key={`${step.title}-${idx}`}>
                            {idx > 0 && <span className="self-center text-[var(--text-muted)]">-&gt;</span>}
                            <div
                                className="min-w-[150px] rounded-xl border px-3 py-2"
                                style={step.muted ? themedMutedInsetStyle : themedSelectedStyle(step.accent || 'var(--accent-primary)')}
                            >
                                <div className="flex items-center justify-between gap-2">
                                    <span className="text-sm font-semibold text-[var(--text-primary)]">{idx + 1}. {step.title}</span>
                                    {step.optional && (
                                        <span
                                            className="rounded-full border px-1.5 py-0.5 text-[10px] uppercase tracking-wide"
                                            style={{ borderColor: 'color-mix(in srgb, var(--border-primary) 75%, transparent)', color: 'var(--text-secondary)' }}
                                        >
                                            Optional
                                        </span>
                                    )}
                                </div>
                                <div className="mt-1 text-[11px] text-[var(--text-secondary)]">{step.detail}</div>
                            </div>
                        </React.Fragment>
                    ));
                })()}
            </div>
            <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
                {interactiveWorkflow && (
                    <span className="rounded-full border px-2.5 py-1" style={themedTagStyle('var(--warning)')}>
                        Interactive review enabled
                    </span>
                )}
                {effectiveRunFrustratometer && (
                    <span className="rounded-full border px-2.5 py-1" style={themedTagStyle('var(--error)')}>
                        Frustration analysis
                    </span>
                )}
                {useManualMutagenesis && (
                    <span className="rounded-full border px-2.5 py-1" style={themedTagStyle('var(--success)')}>
                        Manual mutation sets
                    </span>
                )}
                {effectiveUseAntiberty && (
                    <span className="rounded-full border px-2.5 py-1" style={themedTagStyle('var(--warning)')}>
                        AntiBERTy scoring
                    </span>
                )}
                {!effectiveRunFrustratometer && !effectiveUseAntiberty && (
                    <span className="rounded-full border border-slate-700 bg-slate-800/60 px-2.5 py-1 text-slate-400">
                        No optional QC stages enabled
                    </span>
                )}
            </div>
        </div>

        </div>
        </>
    );
};
