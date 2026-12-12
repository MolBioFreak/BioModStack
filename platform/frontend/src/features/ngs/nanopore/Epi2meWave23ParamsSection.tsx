import { isEpi2meWave23WorkflowKey, type Epi2meWave23WorkflowKey, type WorkflowKey } from '../../../lib/nanoporeWorkflow';
import {
    type Epi2meClassifier,
    type Epi2meSingleCellKitName,
    type Epi2meWave23ParamsState,
} from './epi2meWave23Helpers';
import { TASK_FLOW_CARD, TASK_FLOW_LABEL, TASK_FLOW_PANEL } from './types';

export interface Epi2meWave23ParamsSectionProps {
    selectedWorkflow: WorkflowKey;
    params: Epi2meWave23ParamsState;
    onChange: <K extends keyof Epi2meWave23ParamsState>(key: K, value: Epi2meWave23ParamsState[K]) => void;
}

const INPUT_CLASS = 'mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-1.5 text-sm text-[var(--text-primary)]';
const LABEL_CLASS = 'block text-xs text-[var(--text-secondary)]';
const CHECKBOX_LABEL_CLASS = 'flex items-center gap-2 text-sm text-[var(--text-primary)]';

const SECTION_TITLES: Readonly<Record<Epi2meWave23WorkflowKey, string>> = {
    metagenomics: 'EPI2ME Metagenomics Parameters',
    wf16s: 'EPI2ME 16S Parameters',
    transcriptomes: 'EPI2ME Transcriptomes Parameters',
    singleCell: 'EPI2ME Single Cell Parameters',
    humanVariation: 'EPI2ME Human Variation Parameters',
    somaticVariation: 'EPI2ME Somatic Variation Parameters',
};

export function Epi2meWave23ParamsSection({ selectedWorkflow, params, onChange }: Epi2meWave23ParamsSectionProps) {
    if (!isEpi2meWave23WorkflowKey(selectedWorkflow)) return null;

    return (
        <section className={`${TASK_FLOW_PANEL} space-y-3`} aria-label="EPI2ME Wave 2 and 3 workflow parameters" data-testid="epi2me-wave23-params">
            <div className={TASK_FLOW_LABEL}>{SECTION_TITLES[selectedWorkflow]}</div>

            {(selectedWorkflow === 'metagenomics' || selectedWorkflow === 'wf16s') && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-1 md:grid-cols-3 gap-3`}>
                    <label className={LABEL_CLASS}>
                        Classifier
                        <select
                            aria-label="EPI2ME classifier"
                            value={params.epi2me_classifier}
                            onChange={(e) => onChange('epi2me_classifier', e.target.value as Epi2meClassifier)}
                            className={INPUT_CLASS}
                        >
                            <option value="kraken2">kraken2</option>
                            <option value="minimap2">minimap2</option>
                        </select>
                    </label>
                    <label className={LABEL_CLASS}>
                        Database set (optional)
                        <input
                            type="text"
                            aria-label="EPI2ME database set"
                            placeholder="ncbi_16s_18s"
                            value={params.epi2me_database_set}
                            onChange={(e) => onChange('epi2me_database_set', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Database directory (optional)
                        <input
                            type="text"
                            aria-label="EPI2ME database directory"
                            placeholder="/inputs/kraken_db"
                            value={params.epi2me_database_dir}
                            onChange={(e) => onChange('epi2me_database_dir', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                </div>
            )}

            {selectedWorkflow === 'transcriptomes' && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-1 md:grid-cols-2 gap-3 items-end`}>
                    <label className={LABEL_CLASS}>
                        Reference annotation GTF/GFF (optional)
                        <input
                            type="text"
                            aria-label="Reference annotation GTF/GFF path"
                            placeholder="/inputs/genes.gtf"
                            value={params.epi2me_ref_annotation}
                            onChange={(e) => onChange('epi2me_ref_annotation', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={`${CHECKBOX_LABEL_CLASS} pb-1.5`}>
                        <input
                            type="checkbox"
                            aria-label="Direct RNA sequencing"
                            checked={params.epi2me_direct_rna}
                            onChange={(e) => onChange('epi2me_direct_rna', e.target.checked)}
                        />
                        <span>Direct RNA sequencing</span>
                    </label>
                </div>
            )}

            {selectedWorkflow === 'singleCell' && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3`}>
                    <label className={LABEL_CLASS}>
                        10x Kit name
                        <select
                            aria-label="Single-cell kit name"
                            value={params.epi2me_kit_name}
                            onChange={(e) => onChange('epi2me_kit_name', e.target.value as Epi2meSingleCellKitName)}
                            className={INPUT_CLASS}
                        >
                            <option value="3prime">3prime</option>
                            <option value="5prime">5prime</option>
                            <option value="multiome">multiome</option>
                        </select>
                    </label>
                    <label className={LABEL_CLASS}>
                        Kit version (optional)
                        <input
                            type="text"
                            aria-label="Single-cell kit version"
                            placeholder="v3"
                            value={params.epi2me_kit_version}
                            onChange={(e) => onChange('epi2me_kit_version', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Expected cells
                        <input
                            type="number"
                            min={1}
                            aria-label="Expected cells"
                            placeholder="Auto"
                            value={params.epi2me_expected_cells}
                            onChange={(e) => onChange('epi2me_expected_cells', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Reference annotation GTF/GFF
                        <input
                            type="text"
                            aria-label="Reference annotation GTF/GFF path"
                            placeholder="/inputs/genes.gtf"
                            value={params.epi2me_ref_annotation}
                            onChange={(e) => onChange('epi2me_ref_annotation', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                </div>
            )}

            {selectedWorkflow === 'humanVariation' && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-2 md:grid-cols-5 gap-3`}>
                    <label className={CHECKBOX_LABEL_CLASS}>
                        <input
                            type="checkbox"
                            aria-label="Call SNPs and small indels"
                            checked={params.epi2me_snp}
                            onChange={(e) => onChange('epi2me_snp', e.target.checked)}
                        />
                        <span>SNP / indel</span>
                    </label>
                    <label className={CHECKBOX_LABEL_CLASS}>
                        <input
                            type="checkbox"
                            aria-label="Call structural variants"
                            checked={params.epi2me_sv}
                            onChange={(e) => onChange('epi2me_sv', e.target.checked)}
                        />
                        <span>SV</span>
                    </label>
                    <label className={CHECKBOX_LABEL_CLASS}>
                        <input
                            type="checkbox"
                            aria-label="Call copy number variants"
                            checked={params.epi2me_cnv}
                            onChange={(e) => onChange('epi2me_cnv', e.target.checked)}
                        />
                        <span>CNV</span>
                    </label>
                    <label className={CHECKBOX_LABEL_CLASS}>
                        <input
                            type="checkbox"
                            aria-label="Call short tandem repeats"
                            checked={params.epi2me_str}
                            onChange={(e) => onChange('epi2me_str', e.target.checked)}
                        />
                        <span>STR</span>
                    </label>
                    <label className={CHECKBOX_LABEL_CLASS}>
                        <input
                            type="checkbox"
                            aria-label="Call base modifications"
                            checked={params.epi2me_mod}
                            onChange={(e) => onChange('epi2me_mod', e.target.checked)}
                        />
                        <span>Modified bases</span>
                    </label>
                </div>
            )}

            {selectedWorkflow === 'somaticVariation' && (
                <div className={`${TASK_FLOW_CARD} space-y-3`}>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-end">
                        <label className={LABEL_CLASS}>
                            Matched normal BAM path (optional)
                            <input
                                type="text"
                                aria-label="Matched normal BAM path"
                                placeholder="/inputs/normal.bam"
                                value={params.epi2me_bam_normal}
                                onChange={(e) => onChange('epi2me_bam_normal', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={`${CHECKBOX_LABEL_CLASS} pb-1.5`}>
                            <input
                                type="checkbox"
                                aria-label="Tumor-only mode"
                                checked={params.epi2me_tumor_only}
                                onChange={(e) => onChange('epi2me_tumor_only', e.target.checked)}
                            />
                            <span>Tumor-only mode</span>
                        </label>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                        <label className={CHECKBOX_LABEL_CLASS}>
                            <input
                                type="checkbox"
                                aria-label="Call somatic SNPs"
                                checked={params.epi2me_snp}
                                onChange={(e) => onChange('epi2me_snp', e.target.checked)}
                            />
                            <span>Somatic SNP</span>
                        </label>
                        <label className={CHECKBOX_LABEL_CLASS}>
                            <input
                                type="checkbox"
                                aria-label="Call somatic structural variants"
                                checked={params.epi2me_sv}
                                onChange={(e) => onChange('epi2me_sv', e.target.checked)}
                            />
                            <span>Somatic SV</span>
                        </label>
                        <label className={CHECKBOX_LABEL_CLASS}>
                            <input
                                type="checkbox"
                                aria-label="Call base modifications"
                                checked={params.epi2me_mod}
                                onChange={(e) => onChange('epi2me_mod', e.target.checked)}
                            />
                            <span>Modified bases</span>
                        </label>
                    </div>
                </div>
            )}
        </section>
    );
}
