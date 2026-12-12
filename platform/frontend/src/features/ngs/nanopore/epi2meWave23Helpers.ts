import { type Epi2meWave23WorkflowKey, type WorkflowKey } from '../../../lib/nanoporeWorkflow';

export type Epi2meClassifier = 'kraken2' | 'minimap2';
export type Epi2meSingleCellKitName = '3prime' | '5prime' | 'multiome';

export interface Epi2meWave23ParamsState {
    epi2me_classifier: Epi2meClassifier;
    epi2me_database_set: string;
    epi2me_database_dir: string;
    epi2me_ref_annotation: string;
    epi2me_direct_rna: boolean;
    epi2me_kit_name: Epi2meSingleCellKitName;
    epi2me_kit_version: string;
    epi2me_expected_cells: string;
    epi2me_snp: boolean;
    epi2me_sv: boolean;
    epi2me_cnv: boolean;
    epi2me_str: boolean;
    epi2me_mod: boolean;
    epi2me_bam_normal: string;
    epi2me_tumor_only: boolean;
}

export const EPI2ME_WAVE23_REVIEW_LABELS: Readonly<Record<Epi2meWave23WorkflowKey, string>> = {
    metagenomics: 'EPI2ME METAGENOMICS',
    wf16s: 'EPI2ME 16S',
    transcriptomes: 'EPI2ME TRANSCRIPTOMES',
    singleCell: 'EPI2ME SINGLE CELL',
    humanVariation: 'EPI2ME HUMAN VARIATION',
    somaticVariation: 'EPI2ME SOMATIC VARIATION',
};

function readOptionalNumericText(value: unknown): string {
    if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    if (typeof value === 'string' && value.trim()) return value.trim();
    return '';
}

function parseOptionalInteger(value: string): number | undefined {
    const trimmed = value.trim();
    if (!trimmed) return undefined;
    const parsed = Number(trimmed);
    return Number.isInteger(parsed) && parsed >= 0 ? parsed : undefined;
}

export function initialEpi2meWave23Params(initialValues?: Record<string, unknown>): Epi2meWave23ParamsState {
    const v = initialValues ?? {};
    const kitName: Epi2meSingleCellKitName =
        v.epi2me_kit_name === '5prime' || v.epi2me_kit_name === 'multiome'
            ? v.epi2me_kit_name
            : '3prime';
    return {
        epi2me_classifier: v.epi2me_classifier === 'minimap2' ? 'minimap2' : 'kraken2',
        epi2me_database_set: typeof v.epi2me_database_set === 'string' ? v.epi2me_database_set : '',
        epi2me_database_dir: typeof v.epi2me_database_dir === 'string' ? v.epi2me_database_dir : '',
        epi2me_ref_annotation: typeof v.epi2me_ref_annotation === 'string' ? v.epi2me_ref_annotation : '',
        epi2me_direct_rna: v.epi2me_direct_rna === true,
        epi2me_kit_name: kitName,
        epi2me_kit_version: typeof v.epi2me_kit_version === 'string' ? v.epi2me_kit_version : '',
        epi2me_expected_cells: readOptionalNumericText(v.epi2me_expected_cells),
        epi2me_snp: v.epi2me_snp !== false,
        epi2me_sv: v.epi2me_sv !== false,
        epi2me_cnv: v.epi2me_cnv === true,
        epi2me_str: v.epi2me_str === true,
        epi2me_mod: v.epi2me_mod === true,
        epi2me_bam_normal: typeof v.epi2me_bam_normal === 'string' ? v.epi2me_bam_normal : '',
        epi2me_tumor_only: v.epi2me_tumor_only === true,
    };
}

export function buildEpi2meWave23Payload(
    selectedWorkflow: WorkflowKey,
    state: Epi2meWave23ParamsState,
): Record<string, string | number | boolean> {
    if (selectedWorkflow === 'metagenomics' || selectedWorkflow === 'wf16s') {
        const dbSet = state.epi2me_database_set.trim();
        const dbDir = state.epi2me_database_dir.trim();
        return {
            epi2me_classifier: state.epi2me_classifier,
            ...(dbSet ? { epi2me_database_set: dbSet } : {}),
            ...(dbDir ? { epi2me_database_dir: dbDir } : {}),
        };
    }
    if (selectedWorkflow === 'transcriptomes') {
        const refAnn = state.epi2me_ref_annotation.trim();
        return {
            epi2me_direct_rna: state.epi2me_direct_rna,
            ...(refAnn ? { epi2me_ref_annotation: refAnn } : {}),
        };
    }
    if (selectedWorkflow === 'singleCell') {
        const kitVersion = state.epi2me_kit_version.trim();
        const expectedCells = parseOptionalInteger(state.epi2me_expected_cells);
        const refAnn = state.epi2me_ref_annotation.trim();
        return {
            epi2me_kit_name: state.epi2me_kit_name,
            ...(kitVersion ? { epi2me_kit_version: kitVersion } : {}),
            ...(expectedCells !== undefined ? { epi2me_expected_cells: expectedCells } : {}),
            ...(refAnn ? { epi2me_ref_annotation: refAnn } : {}),
        };
    }
    if (selectedWorkflow === 'humanVariation') {
        return {
            epi2me_snp: state.epi2me_snp,
            epi2me_sv: state.epi2me_sv,
            epi2me_cnv: state.epi2me_cnv,
            epi2me_str: state.epi2me_str,
            epi2me_mod: state.epi2me_mod,
        };
    }
    if (selectedWorkflow === 'somaticVariation') {
        const bamNormal = state.epi2me_bam_normal.trim();
        return {
            epi2me_tumor_only: state.epi2me_tumor_only,
            epi2me_snp: state.epi2me_snp,
            epi2me_sv: state.epi2me_sv,
            epi2me_mod: state.epi2me_mod,
            ...(bamNormal ? { epi2me_bam_normal: bamNormal } : {}),
        };
    }
    return {};
}
