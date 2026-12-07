import { isEpi2meWave1WorkflowKey, type WorkflowKey } from '../../../lib/nanoporeWorkflow';
import { type Epi2meWave1ParamsState } from './helpers';
import { TASK_FLOW_CARD, TASK_FLOW_LABEL, TASK_FLOW_PANEL } from './types';

export interface Epi2meWave1ParamsSectionProps {
    selectedWorkflow: WorkflowKey;
    params: Epi2meWave1ParamsState;
    onChange: <K extends keyof Epi2meWave1ParamsState>(key: K, value: Epi2meWave1ParamsState[K]) => void;
}

const INPUT_CLASS = 'mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-1.5 text-sm text-[var(--text-primary)]';
const LABEL_CLASS = 'block text-xs text-[var(--text-secondary)]';

export function Epi2meWave1ParamsSection({ selectedWorkflow, params, onChange }: Epi2meWave1ParamsSectionProps) {
    if (!isEpi2meWave1WorkflowKey(selectedWorkflow)) return null;

    return (
        <section className={`${TASK_FLOW_PANEL} space-y-3`} aria-label="EPI2ME workflow parameters" data-testid="epi2me-wave1-params">
            <div className={TASK_FLOW_LABEL}>
                {selectedWorkflow === 'bacterialGenomes' && 'EPI2ME Bacterial Genomes Parameters'}
                {selectedWorkflow === 'amplicon' && 'EPI2ME Amplicon Parameters'}
                {selectedWorkflow === 'aavQc' && 'EPI2ME AAV QC Parameters'}
            </div>

            {selectedWorkflow === 'bacterialGenomes' && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-1 md:grid-cols-2 gap-3`}>
                    <label className="flex items-center gap-2 text-sm text-[var(--text-primary)]">
                        <input
                            type="checkbox"
                            aria-label="Run isolates AMR, MLST and typing"
                            checked={params.epi2me_isolates}
                            onChange={(e) => onChange('epi2me_isolates', e.target.checked)}
                        />
                        <span>Isolates mode (AMR, MLST &amp; typing)</span>
                    </label>
                    <label className="flex items-center gap-2 text-sm text-[var(--text-primary)]">
                        <input
                            type="checkbox"
                            aria-label="Reference-based analysis"
                            checked={params.epi2me_reference_based}
                            onChange={(e) => onChange('epi2me_reference_based', e.target.checked)}
                        />
                        <span>Reference-based variant calling</span>
                    </label>
                    <label className={`${LABEL_CLASS} md:col-span-2`}>
                        Sample sheet CSV path (optional)
                        <input
                            type="text"
                            aria-label="EPI2ME sample sheet path"
                            placeholder="/inputs/samples.csv"
                            value={params.epi2me_sample_sheet}
                            onChange={(e) => onChange('epi2me_sample_sheet', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                </div>
            )}

            {selectedWorkflow === 'amplicon' && (
                <div className={`${TASK_FLOW_CARD} grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3`}>
                    <label className={`${LABEL_CLASS} md:col-span-2 lg:col-span-4`}>
                        Primers / amplicons BED path (optional)
                        <input
                            type="text"
                            aria-label="EPI2ME amplicon BED path"
                            placeholder="/inputs/primers.bed"
                            value={params.epi2me_bed}
                            onChange={(e) => onChange('epi2me_bed', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Min read length (bp)
                        <input
                            type="number"
                            min={0}
                            aria-label="Min read length"
                            placeholder="Auto"
                            value={params.epi2me_min_read_length}
                            onChange={(e) => onChange('epi2me_min_read_length', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Max read length (bp)
                        <input
                            type="number"
                            min={0}
                            aria-label="Max read length"
                            placeholder="Auto"
                            value={params.epi2me_max_read_length}
                            onChange={(e) => onChange('epi2me_max_read_length', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                    <label className={LABEL_CLASS}>
                        Number of amplicons
                        <input
                            type="number"
                            min={1}
                            aria-label="Number of amplicons"
                            placeholder="Auto"
                            value={params.epi2me_number_of_amplicons}
                            onChange={(e) => onChange('epi2me_number_of_amplicons', e.target.value)}
                            className={INPUT_CLASS}
                        />
                    </label>
                </div>
            )}

            {selectedWorkflow === 'aavQc' && (
                <div className={`${TASK_FLOW_CARD} space-y-3`}>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                        <label className={LABEL_CLASS}>
                            Host genome FASTA
                            <input
                                type="text"
                                aria-label="Host genome FASTA"
                                placeholder="/inputs/host.fa"
                                value={params.epi2me_ref_host}
                                onChange={(e) => onChange('epi2me_ref_host', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            Helper plasmid FASTA
                            <input
                                type="text"
                                aria-label="Helper plasmid FASTA"
                                placeholder="/inputs/helper.fa"
                                value={params.epi2me_ref_helper}
                                onChange={(e) => onChange('epi2me_ref_helper', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            Rep-Cap plasmid FASTA
                            <input
                                type="text"
                                aria-label="Rep-Cap plasmid FASTA"
                                placeholder="/inputs/rep_cap.fa"
                                value={params.epi2me_ref_rep_cap}
                                onChange={(e) => onChange('epi2me_ref_rep_cap', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            Transgene plasmid FASTA
                            <input
                                type="text"
                                aria-label="Transgene plasmid FASTA"
                                placeholder="/inputs/transgene.fa"
                                value={params.epi2me_ref_transgene_plasmid}
                                onChange={(e) => onChange('epi2me_ref_transgene_plasmid', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                    </div>
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                        <label className={LABEL_CLASS}>
                            ITR1 start
                            <input
                                type="number"
                                min={0}
                                aria-label="ITR1 start"
                                value={params.epi2me_itr1_start}
                                onChange={(e) => onChange('epi2me_itr1_start', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            ITR1 end
                            <input
                                type="number"
                                min={0}
                                aria-label="ITR1 end"
                                value={params.epi2me_itr1_end}
                                onChange={(e) => onChange('epi2me_itr1_end', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            ITR2 start
                            <input
                                type="number"
                                min={0}
                                aria-label="ITR2 start"
                                value={params.epi2me_itr2_start}
                                onChange={(e) => onChange('epi2me_itr2_start', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                        <label className={LABEL_CLASS}>
                            ITR2 end
                            <input
                                type="number"
                                min={0}
                                aria-label="ITR2 end"
                                value={params.epi2me_itr2_end}
                                onChange={(e) => onChange('epi2me_itr2_end', e.target.value)}
                                className={INPUT_CLASS}
                            />
                        </label>
                    </div>
                </div>
            )}
        </section>
    );
}
