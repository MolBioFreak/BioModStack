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
    isEpi2meWave23WorkflowKey,
    isEpi2meWorkflowKey,
    isNanoporeWorkflowKey,
    workflowKeyForOntWorkflowId,
    type WorkflowKey,
} from '../../src/lib/nanoporeWorkflow';
import { isNgsJob } from '../../src/lib/ngsResultRouting';
import { ontWorkflowDisplayName, stageDisplayName } from '../../src/features/ngs/toolkit/artifactPaths';
import { STAGE_LABELS } from '../../src/features/ngs/toolkit/types';
import {
    computeReviewWorkflowLabel,
    resolveInitialWorkflow,
    resolveWorkflowId,
} from '../../src/features/ngs/nanopore/helpers';
import {
    buildEpi2meWave23Payload,
    initialEpi2meWave23Params,
    type Epi2meWave23ParamsState,
} from '../../src/features/ngs/nanopore/epi2meWave23Helpers';
import { Epi2meWave23ParamsSection } from '../../src/features/ngs/nanopore/Epi2meWave23ParamsSection';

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

function setSelectValue(select: HTMLSelectElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')?.set;
    act(() => {
        setter?.call(select, value);
        select.dispatchEvent(new Event('change', { bubbles: true }));
    });
}

function clickCheckbox(input: HTMLInputElement) {
    act(() => {
        input.click();
    });
}

function StatefulWave23Harness({
    workflow,
    initial,
    onPayload,
}: {
    workflow: WorkflowKey;
    initial?: Record<string, unknown>;
    onPayload?: (payload: Record<string, string | number | boolean>) => void;
}) {
    const [params, setParams] = useState<Epi2meWave23ParamsState>(() => initialEpi2meWave23Params(initial));
    const handleChange = <K extends keyof Epi2meWave23ParamsState>(key: K, value: Epi2meWave23ParamsState[K]) => {
        setParams((current) => {
            const next = { ...current, [key]: value };
            onPayload?.(buildEpi2meWave23Payload(workflow, next));
            return next;
        });
    };
    return <Epi2meWave23ParamsSection selectedWorkflow={workflow} params={params} onChange={handleChange} />;
}

describe('EPI2ME Wave 2 & 3 workflow registration', () => {
    const wave23 = [
        { key: 'metagenomics' as const, id: 'wf_metagenomics', label: 'EPI2ME Metagenomics', review: 'EPI2ME METAGENOMICS' },
        { key: 'wf16s' as const, id: 'wf_16s', label: 'EPI2ME 16S', review: 'EPI2ME 16S' },
        { key: 'transcriptomes' as const, id: 'wf_transcriptomes', label: 'EPI2ME Transcriptomes', review: 'EPI2ME TRANSCRIPTOMES' },
        { key: 'singleCell' as const, id: 'wf_single_cell', label: 'EPI2ME Single Cell', review: 'EPI2ME SINGLE CELL' },
        { key: 'humanVariation' as const, id: 'wf_human_variation', label: 'EPI2ME Human Variation', review: 'EPI2ME HUMAN VARIATION' },
        { key: 'somaticVariation' as const, id: 'wf_somatic_variation', label: 'EPI2ME Somatic Variation', review: 'EPI2ME SOMATIC VARIATION' },
    ];

    it('registers all 6 Wave 2 & 3 workflows across nanoporeWorkflow, helpers, displayNames, toolkit, and ngsResultRouting', () => {
        for (const wf of wave23) {
            expect(ONT_WORKFLOW_ID_BY_KEY[wf.key]).toBe(wf.id);
            expect(isNanoporeWorkflowKey(wf.key)).toBe(true);
            expect(isEpi2meWave23WorkflowKey(wf.key)).toBe(true);
            expect(isEpi2meWorkflowKey(wf.key)).toBe(true);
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
        expect(isEpi2meWave23WorkflowKey('dna')).toBe(false);
        expect(isEpi2meWave23WorkflowKey('bacterialGenomes')).toBe(false);
    });
});

describe('Epi2meWave23ParamsSection mounted behavior', () => {
    it('renders nothing for non-Wave-2/3 workflows', () => {
        const host = renderMounted(<StatefulWave23Harness workflow="dna" />);
        expect(host.querySelector('[data-testid="epi2me-wave23-params"]')).toBeNull();
    });

    it('renders and updates wf_metagenomics and wf_16s parameters', () => {
        for (const workflow of ['metagenomics', 'wf16s'] as const) {
            let latestPayload: Record<string, string | number | boolean> = {};
            const host = renderMounted(
                <StatefulWave23Harness workflow={workflow} onPayload={(p) => { latestPayload = p; }} />,
            );

            const classifier = host.querySelector<HTMLSelectElement>('select[aria-label="EPI2ME classifier"]');
            const dbSet = host.querySelector<HTMLInputElement>('input[aria-label="EPI2ME database set"]');
            const dbDir = host.querySelector<HTMLInputElement>('input[aria-label="EPI2ME database directory"]');
            expect(classifier?.value).toBe('kraken2');

            setSelectValue(classifier!, 'minimap2');
            setInputValue(dbSet!, 'ncbi_16s_18s');
            setInputValue(dbDir!, '/inputs/db_dir');

            expect(latestPayload).toEqual({
                epi2me_classifier: 'minimap2',
                epi2me_database_set: 'ncbi_16s_18s',
                epi2me_database_dir: '/inputs/db_dir',
            });
            act(() => {
                root?.unmount();
            });
            root = null;
            container?.remove();
            container = null;
        }
    });

    it('renders and updates wf_transcriptomes parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulWave23Harness workflow="transcriptomes" onPayload={(p) => { latestPayload = p; }} />,
        );

        const refAnn = host.querySelector<HTMLInputElement>('input[aria-label="Reference annotation GTF/GFF path"]');
        const directRna = host.querySelector<HTMLInputElement>('input[aria-label="Direct RNA sequencing"]');
        expect(directRna?.checked).toBe(false);

        setInputValue(refAnn!, '/inputs/gencode.gtf');
        clickCheckbox(directRna!);

        expect(latestPayload).toEqual({
            epi2me_ref_annotation: '/inputs/gencode.gtf',
            epi2me_direct_rna: true,
        });
    });

    it('renders and updates wf_single_cell parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulWave23Harness workflow="singleCell" onPayload={(p) => { latestPayload = p; }} />,
        );

        const kitName = host.querySelector<HTMLSelectElement>('select[aria-label="Single-cell kit name"]');
        const kitVer = host.querySelector<HTMLInputElement>('input[aria-label="Single-cell kit version"]');
        const expectedCells = host.querySelector<HTMLInputElement>('input[aria-label="Expected cells"]');
        const refAnn = host.querySelector<HTMLInputElement>('input[aria-label="Reference annotation GTF/GFF path"]');
        expect(kitName?.value).toBe('3prime');

        setSelectValue(kitName!, '5prime');
        setInputValue(kitVer!, 'v2');
        setInputValue(expectedCells!, '5000');
        setInputValue(refAnn!, '/inputs/sc_genes.gtf');

        expect(latestPayload).toEqual({
            epi2me_kit_name: '5prime',
            epi2me_kit_version: 'v2',
            epi2me_expected_cells: 5000,
            epi2me_ref_annotation: '/inputs/sc_genes.gtf',
        });
    });

    it('renders and updates wf_human_variation parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulWave23Harness workflow="humanVariation" onPayload={(p) => { latestPayload = p; }} />,
        );

        const snp = host.querySelector<HTMLInputElement>('input[aria-label="Call SNPs and small indels"]');
        const sv = host.querySelector<HTMLInputElement>('input[aria-label="Call structural variants"]');
        const cnv = host.querySelector<HTMLInputElement>('input[aria-label="Call copy number variants"]');
        const str = host.querySelector<HTMLInputElement>('input[aria-label="Call short tandem repeats"]');
        const mod = host.querySelector<HTMLInputElement>('input[aria-label="Call base modifications"]');

        expect(snp?.checked).toBe(true);
        expect(sv?.checked).toBe(true);
        expect(cnv?.checked).toBe(false);
        expect(str?.checked).toBe(false);
        expect(mod?.checked).toBe(false);

        clickCheckbox(snp!);
        clickCheckbox(cnv!);
        clickCheckbox(str!);
        clickCheckbox(mod!);

        expect(latestPayload).toEqual({
            epi2me_snp: false,
            epi2me_sv: true,
            epi2me_cnv: true,
            epi2me_str: true,
            epi2me_mod: true,
        });
    });

    it('renders and updates wf_somatic_variation parameters', () => {
        let latestPayload: Record<string, string | number | boolean> = {};
        const host = renderMounted(
            <StatefulWave23Harness workflow="somaticVariation" onPayload={(p) => { latestPayload = p; }} />,
        );

        const normalBam = host.querySelector<HTMLInputElement>('input[aria-label="Matched normal BAM path"]');
        const tumorOnly = host.querySelector<HTMLInputElement>('input[aria-label="Tumor-only mode"]');
        const snp = host.querySelector<HTMLInputElement>('input[aria-label="Call somatic SNPs"]');
        const sv = host.querySelector<HTMLInputElement>('input[aria-label="Call somatic structural variants"]');
        const mod = host.querySelector<HTMLInputElement>('input[aria-label="Call base modifications"]');

        setInputValue(normalBam!, '/inputs/normal.bam');
        clickCheckbox(tumorOnly!);
        clickCheckbox(sv!);
        clickCheckbox(mod!);

        expect(snp?.checked).toBe(true);
        expect(latestPayload).toEqual({
            epi2me_bam_normal: '/inputs/normal.bam',
            epi2me_tumor_only: true,
            epi2me_snp: true,
            epi2me_sv: false,
            epi2me_mod: true,
        });
    });
});
