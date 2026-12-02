import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface SubmitActionBarProps {
    controller: AntibodyDenovoController;
}

export const SubmitActionBar = ({ controller }: SubmitActionBarProps) => {
    const {
        setWorkspaceSection, deNovoGenerator, launchReasons, fampnnError, setShowTemplateManager,
        setShowDebugSettings, showOnlyCoreGeneratorStep, effectiveSeqDesigner, anyPpiFlowStageEnabled, effectiveRunStructureValidation,
        effectiveRunFrustratometer,
    } = controller;
    const {
        isRefinementMode, refinementInputCount, refinementHasLaunchSource, useManualMutagenesis, mutagenesisLaunchMode,
    } = controller.refinement;
    const {
        targetPdb, targetSource, isUploading, uploadedPath, selectedResidues,
    } = controller.target;
    const { hasPpiFlowSeedLaunchInput } = controller.generators;
    const { submitMutation, launchMutagenesisMutation, handleSubmit } = controller.submission;
    return (
        <>
        {launchReasons.some(reason => reason.missing) && <ul aria-label="Missing launch requirements" className="mt-4 text-sm text-[var(--text-secondary)]">
            {launchReasons.filter(reason => reason.missing).map(reason => <li key={reason.label}><button type="button" onClick={() => { setWorkspaceSection(reason.section); if (reason.section === 'expert') setShowDebugSettings(true); }}>{reason.label} →</button></li>)}
        </ul>}
        {/* Submit Button */}
        <div className="sticky bottom-3 z-20 mt-6 flex flex-wrap justify-end gap-3 rounded-xl border border-slate-700/80 bg-slate-900/95 px-4 py-3 shadow-xl backdrop-blur">
            {/* Template Manager Button */}
            <button
                type="button"
                onClick={() => setShowTemplateManager(true)}
                className="px-6 py-3 text-accent bg-accent/20 hover:bg-accent/30 border border-accent/30 font-medium rounded-lg transition-colors flex items-center gap-2"
            >
                Save Template
            </button>
            <button
                onClick={handleSubmit}
                disabled={
                    (effectiveSeqDesigner === 'fampnn' && Boolean(fampnnError)) ||
                    submitMutation.isPending ||
                    launchMutagenesisMutation.isPending ||
                    isUploading ||
                    (isRefinementMode && !refinementHasLaunchSource) ||
                    // Refinement mode and skip modes don't require target PDB or hotspots
                    (!(isRefinementMode || deNovoGenerator === 'ppiflow') && (!(targetPdb || targetSource?.path || uploadedPath) || selectedResidues.size === 0)) ||
                    (!isRefinementMode && deNovoGenerator === 'ppiflow' && !hasPpiFlowSeedLaunchInput) ||
                    (isRefinementMode && !useManualMutagenesis && effectiveSeqDesigner === 'none' && !anyPpiFlowStageEnabled && !effectiveRunStructureValidation && !effectiveRunFrustratometer)
                }
                className="px-6 py-3 bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 disabled:text-slate-500 text-white font-medium rounded-lg transition-colors flex items-center gap-2"
            >
                {isUploading ? (
                    <>
                        Uploading PDB...
                    </>
                ) : (submitMutation.isPending || launchMutagenesisMutation.isPending) ? (
                    <>
                        Submitting...
                    </>
                ) : isRefinementMode ? (
                    <>
                        {useManualMutagenesis
                            ? (mutagenesisLaunchMode === 'seeded_refinement' ? 'Launch Mutation-Seeded Refinement' : 'Launch Exact Mutant Evaluation')
                            : 'Launch Antibody Refinement'} ({refinementInputCount} outputs)
                    </>
                ) : deNovoGenerator === 'boltzgen' ? (
                    <>
                        Launch BoltzGen Nanobody Batch
                    </>
                ) : deNovoGenerator === 'ppiflow' ? (
                    <>
                        Launch PPIFlow Seeded Batch
                    </>
                ) : showOnlyCoreGeneratorStep ? (
                    <>
                        Launch RFantibody Batch ({selectedResidues.size} hotspots)
                    </>
                ) : (
                    <>
                        Launch De Novo Binder Pipeline ({selectedResidues.size} hotspots)
                    </>
                )}
            </button>
        </div>


        </>
    );
};
