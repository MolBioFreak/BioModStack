import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';

import {
    getModeDisplayName,
    getModelDisplayName,
    getStageDisplayName,
} from '../../src/constants/displayNames';
import {
    ONT_WORKFLOW_ID_BY_KEY,
    isEpi2meWave1WorkflowKey,
    isNanoporeWorkflowKey,
    workflowKeyForOntWorkflowId,
    type WorkflowKey,
} from '../../src/lib/nanoporeWorkflow';
import { isNgsJob } from '../../src/lib/ngsResultRouting';
import { ontWorkflowDisplayName, stageDisplayName } from '../../src/features/ngs/toolkit/artifactPaths';
import { STAGE_LABELS } from '../../src/features/ngs/toolkit/types';
import {
    buildEpi2meWave1Payload,
    computeReviewWorkflowLabel,
    initialEpi2meWave1Params,
    resolveInitialWorkflow,
    resolveWorkflowId,
    type Epi2meWave1ParamsState,
} from '../../src/features/ngs/nanopore/helpers';
import { Epi2meWave1ParamsSection } from '../../src/features/ngs/nanopore/Epi2meWave1ParamsSection';

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    container?.remove();
    container = null;
});

function renderMounted(node: React.ReactElement): HTMLDivElement {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
        root?.render(node);
    });
    return container;
}

function setInputValue(input: HTMLInputElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    act(() => {
        setter?.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
    });
}

function clickCheckbox(input: HTMLInputElement) {
    act(() => {
        input.click();
    });
}

function StatefulParamsHarness({
    workflow,
    initial,
    onPayload,
}: {
    workflow: WorkflowKey;
    initial?: Record<string, unknown>;
    onPayload?: (payload: Record<string, string | number | boolean>) => void;
}) {
    const [params, setParams] = useState<Epi2meWave1ParamsState>(() => initialEpi2meWave1Params(initial));
    const handleChange = <K extends keyof Epi2meWave1ParamsState>(key: K, value: Epi2meWave1ParamsState[K]) => {
        setParams((current) => {
            const next = { ...current, [key]: value };
            onPayload?.(buildEpi2meWave1Payload(workflow, next));
            return next;
        });
    };
    return <Epi2meWave1ParamsSection selectedWorkflow={workflow} params={params} onChange={handleChange} />;
}

describe('EPI2ME Wave 1 workflow registration', () => {
    const wave1 = [
        { key: 'bacterialGenomes' as const, id: 'wf_bacterial_genomes', label: 'EPI2ME Bacterial Genomes', review: 'EPI2ME BACTERIAL GENOMES' },
        { key: 'amplicon' as const, id: 'wf_amplicon', label: 'EPI2ME Amplicon', review: 'EPI2ME AMPLICON' },
        { key: 'aavQc' as const, id: 'wf_aav_qc', label: 'EPI2ME AAV QC', review: 'EPI2ME AAV QC' },
    ];

    it('registers all 3 Wave 1 workflows in nanoporeWorkflow, helpers, displayNames, toolkit, and ngsResultRouting', () => {
        for (const wf of wave1) {
            expect(ONT_WORKFLOW_ID_BY_KEY[wf.key]).toBe(wf.id);
            expect(isNanoporeWorkflowKey(wf.key)).toBe(true);
            expect(isEpi2meWave1WorkflowKey(wf.key)).toBe(true);
            expect(workflowKeyForOntWorkflowId(wf.id)).toBe(wf.key);

            expect(resolveWorkflowId(wf.key)).toBe(wf.id);
            expect(resolveInitialWorkflow({ ontWorkflowId: wf.id })).toBe(wf.key);
            expect(computeReviewWorkflowLabel(wf.key)).toBe(wf.review);

            expect(getModeDisplayName(wf.id)).toBe(wf.label);
            expect(getModelDisplayName(wf.id)).toBe(wf.label);
            expect(getStageDisplayName(wf.id)).toBe(wf.label);
            expect(STAGE_LABELS[wf.id]).toBe(wf.label);
            expect(stageDisplayName(wf.id)).toBe(wf.label);
            expect(ontWorkflowDisplayName(wf.id, wf.id)).toBe(wf.label);

            expect(isNgsJob({ model_id: wf.id })).toBe(true);
            expect(isNgsJob({ model_id: null, params: { ont_workflow_id: wf.id } })).toBe(true);
            expect(isNgsJob({ model_id: null, mode: wf.id })).toBe(true);
        }
        expect(isEpi2meWave1WorkflowKey('clone')).toBe(false);
        expect(isEpi2meWave1WorkflowKey('dna')).toBe(false);
    });
});

describe('Epi2meWave1ParamsSection mounted behavior', () => {
    it('renders nothing for non-Wave-1 workflows', () => {
        const host = renderMounted(<StatefulParamsHarness workflow="dna" />);
        expect(host.querySelector('[data-testid="epi2me-wave1-params"]')).toBeNull();
    });

    it('renders and updates wf_bacterial_genomes parameters with expected defaults', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulParamsHarness workflow="bacterialGenomes" onPayload={(p) => { latestPayload = p; }} />,
        );

        const isolates = host.querySelector<HTMLInputElement>('input[aria-label="Run isolates AMR, MLST and typing"]');
        const refBased = host.querySelector<HTMLInputElement>('input[aria-label="Reference-based analysis"]');
        const sheet = host.querySelector<HTMLInputElement>('input[aria-label="EPI2ME sample sheet path"]');
        expect(isolates?.checked).toBe(true);
        expect(refBased?.checked).toBe(false);
        expect(sheet?.value).toBe('');

        clickCheckbox(isolates!);
        clickCheckbox(refBased!);
        setInputValue(sheet!, '/inputs/bacterial_samples.csv');

        expect(isolates?.checked).toBe(false);
        expect(refBased?.checked).toBe(true);
        expect(latestPayload).toEqual({
            epi2me_isolates: false,
            epi2me_reference_based: true,
            epi2me_sample_sheet: '/inputs/bacterial_samples.csv',
        });
    });

    it('renders and updates wf_amplicon parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulParamsHarness workflow="amplicon" onPayload={(p) => { latestPayload = p; }} />,
        );

        const bed = host.querySelector<HTMLInputElement>('input[aria-label="EPI2ME amplicon BED path"]');
        const minLen = host.querySelector<HTMLInputElement>('input[aria-label="Min read length"]');
        const maxLen = host.querySelector<HTMLInputElement>('input[aria-label="Max read length"]');
        const numAmp = host.querySelector<HTMLInputElement>('input[aria-label="Number of amplicons"]');

        setInputValue(bed!, '/inputs/primers.bed');
        setInputValue(minLen!, '250');
        setInputValue(maxLen!, '1200');
        setInputValue(numAmp!, '12');

        expect(latestPayload).toEqual({
            epi2me_bed: '/inputs/primers.bed',
            epi2me_min_read_length: 250,
            epi2me_max_read_length: 1200,
            epi2me_number_of_amplicons: 12,
        });
    });

    it('renders and updates wf_aav_qc parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulParamsHarness workflow="aavQc" onPayload={(p) => { latestPayload = p; }} />,
        );

        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="Host genome FASTA"]')!, '/inputs/hg38.fa');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="Helper plasmid FASTA"]')!, '/inputs/helper.fa');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="Rep-Cap plasmid FASTA"]')!, '/inputs/rep_cap.fa');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="Transgene plasmid FASTA"]')!, '/inputs/transgene.fa');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="ITR1 start"]')!, '11');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="ITR1 end"]')!, '156');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="ITR2 start"]')!, '4520');
        setInputValue(host.querySelector<HTMLInputElement>('input[aria-label="ITR2 end"]')!, '4665');

        expect(latestPayload).toEqual({
            epi2me_ref_host: '/inputs/hg38.fa',
            epi2me_ref_helper: '/inputs/helper.fa',
            epi2me_ref_rep_cap: '/inputs/rep_cap.fa',
            epi2me_ref_transgene_plasmid: '/inputs/transgene.fa',
            epi2me_itr1_start: 11,
            epi2me_itr1_end: 156,
            epi2me_itr2_start: 4520,
            epi2me_itr2_end: 4665,
        });
    });
});
