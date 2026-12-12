import type { MetricLayer, MetricValue } from '../../structureViewer/metrics/metricContracts';
import {
    assessMeasurement,
    type ViewerDistanceMeasurement,
} from '../../structureViewer/contracts/measurements';
import type { AtomRef, ResidueRef } from '../../structureViewer/contracts/structureIdentity';
import {
    FRUSTRATOMETER_THRESHOLDS,
    classifyFrustrationIndex,
    formatResidueIdentityLabel,
    type FrustratometerContactRow,
    type FrustratometerResidueIdentity,
    type FrustratometerResidueRow,
} from '../../lib/frustratometerApi';

export type ContactMeasurementAtomMode = 'cb_or_ca' | 'ca';

export const FRUSTRATOMETER_HEX: Readonly<Record<'highly' | 'neutral' | 'minimally' | 'unavailable', string>> = {
    highly: '#ef4444',
    neutral: '#f59e0b',
    minimally: '#06b6d4',
    unavailable: '#64748b',
};

export const FRUSTRATOMETER_METRIC_ID = 'pytorch-frustratometer-singleresidue' as const;

type ResidueMetricLayer = Extract<MetricLayer, { descriptor: { dimension: 'residue-scalar' } }>;

export function residueRefForRepairedStructure(
    ident: Pick<FrustratometerResidueIdentity, 'chain' | 'res_idx'>,
    documentId = 'primary',
): ResidueRef {
    return {
        documentId,
        authAsymId: ident.chain,
        authSeqId: ident.res_idx,
    };
}

export function contactAtomName(aa: string | null | undefined, atomMode: ContactMeasurementAtomMode): 'CA' | 'CB' {
    if (atomMode === 'ca') return 'CA';
    const normalized = String(aa ?? '').trim().toUpperCase();
    if (normalized === 'G' || normalized === 'GLY') return 'CA';
    return 'CB';
}

/**
 * Builds the native StructureWorkbench MetricLayer for single-residue calculated
 * frustration indices. Rebuilt/excluded rows (gap_inserted / excluded) or non-finite
 * scores are recorded with missingness='unavailable' and never coerced to 0.
 */
export function buildFrustratometerResidueMetricLayer(
    residues: readonly FrustratometerResidueRow[],
    options: {
        documentId?: string;
        jobId?: string;
        packageVersion?: string | null;
    } = {},
): ResidueMetricLayer {
    const documentId = options.documentId ?? 'primary';
    const values: MetricValue<ResidueRef>[] = [];
    let minVal = Number.POSITIVE_INFINITY;
    let maxVal = Number.NEGATIVE_INFINITY;

    for (const row of residues) {
        const identity = residueRefForRepairedStructure(row, documentId);
        if (!row.is_observed || row.frst_index == null || !Number.isFinite(row.frst_index)) {
            values.push({
                identity,
                value: null,
                missingness: 'unavailable',
            });
            continue;
        }
        const value = row.frst_index;
        if (value < minVal) minVal = value;
        if (value > maxVal) maxVal = value;
        const state = row.frst_state ?? classifyFrustrationIndex('singleresidue', value);
        const color = FRUSTRATOMETER_HEX[state === 'highly' || state === 'minimally' || state === 'neutral' ? state : 'unavailable'];
        values.push({
            identity,
            value,
            displayColor: color,
        });
    }

    const sr = FRUSTRATOMETER_THRESHOLDS.singleresidue;
    return {
        descriptor: {
            id: FRUSTRATOMETER_METRIC_ID,
            label: 'Calculated frustration index (single-residue)',
            dimension: 'residue-scalar',
            units: null,
            direction: 'higher_is_better',
            description: 'AWSEM single-residue calculated frustration index from PyTorch Frustratometer.',
            semantics: 'Calculated frustration index; native thresholds <= -1.0 highly frustrated, > 0.55 minimally frustrated. Rebuilt or excluded residues remain unavailable.',
            formula: '(DecoyEnergy - NativeEnergy) / SDEnergy',
            valueRange: Number.isFinite(minVal) && Number.isFinite(maxVal) ? [minVal, maxVal] : [-2.5, 2.5],
            categories: {
                highly: { label: 'Highly frustrated (<= -1.0)', color: FRUSTRATOMETER_HEX.highly },
                neutral: { label: 'Neutral (-1.0 < FI <= 0.55)', color: FRUSTRATOMETER_HEX.neutral },
                minimally: { label: 'Minimally frustrated (> 0.55)', color: FRUSTRATOMETER_HEX.minimally },
            },
            projectionPolicy: 'direct',
            normalization: 'none',
            palette: {
                colors: [FRUSTRATOMETER_HEX.highly, FRUSTRATOMETER_HEX.neutral, FRUSTRATOMETER_HEX.minimally],
                domain: Number.isFinite(minVal) && Number.isFinite(maxVal) ? [minVal, maxVal] : [-2.5, 2.5],
                missingColor: FRUSTRATOMETER_HEX.unavailable,
            },
            provenance: {
                source: 'PyTorch Frustratometer',
                sourceVersion: options.packageVersion ?? undefined,
                jobId: options.jobId,
                parameters: {
                    model_id: 'pytorch_frustratometer',
                    mode: 'singleresidue',
                    highly_max: sr.highly_max ?? -1.0,
                    minimally_min: sr.minimally_min ?? 0.55,
                },
            },
        },
        values,
    };
}

export function buildContactEndpointSelections(
    contact: FrustratometerContactRow | null | undefined,
    documentId = 'primary',
): ResidueRef[] {
    if (!contact) return [];
    return [
        residueRefForRepairedStructure(contact.residue1, documentId),
        residueRefForRepairedStructure(contact.residue2, documentId),
    ];
}

export function buildContactDistanceMeasurement(
    contact: FrustratometerContactRow | null | undefined,
    options: {
        documentId?: string;
        atomMode?: ContactMeasurementAtomMode;
        jobId?: string;
    } = {},
): ViewerDistanceMeasurement | null {
    if (!contact) return null;
    const documentId = options.documentId ?? 'primary';
    const atomMode = options.atomMode ?? 'cb_or_ca';
    const atom1 = contactAtomName(contact.aa1, atomMode);
    const atom2 = contactAtomName(contact.aa2, atomMode);
    const p1: AtomRef = {
        documentId,
        authAsymId: contact.chain1,
        authSeqId: contact.res1,
        authAtomId: atom1,
    };
    const p2: AtomRef = {
        documentId,
        authAsymId: contact.chain2,
        authSeqId: contact.res2,
        authAtomId: atom2,
    };
    const fiText = contact.frst_index != null && Number.isFinite(contact.frst_index)
        ? contact.frst_index.toFixed(3)
        : 'unavailable';
    const label1 = formatResidueIdentityLabel(contact.residue1);
    const label2 = formatResidueIdentityLabel(contact.residue2);
    const candidate: ViewerDistanceMeasurement = {
        type: 'distance',
        measurementId: `frustratometer-contact-${contact.mode}-${contact.chain1}-${contact.res1}-${contact.chain2}-${contact.res2}-${atom1}-${atom2}`,
        label: `${label1} ${contact.aa1} (${atom1}) - ${label2} ${contact.aa2} (${atom2}) · FI ${fiText} · ${contact.welltype}`,
        provenanceRef: `pytorch_frustratometer:${options.jobId ?? 'job'}:${contact.mode}:${contact.chain1}:${contact.res1}-${contact.chain2}:${contact.res2}`,
        points: [p1, p2],
    };
    const assessed = assessMeasurement(candidate);
    return assessed.status === 'ok' ? candidate : null;
}

export function matchResidueFromViewerClick(
    residues: readonly FrustratometerResidueRow[],
    click: { authAsymId?: string; authSeqId?: number; insertionCode?: string },
): FrustratometerResidueRow | null {
    if (!click.authAsymId || click.authSeqId == null) return null;
    const exactRepaired = residues.find(
        (r) => r.chain === click.authAsymId && r.res_idx === click.authSeqId,
    );
    if (exactRepaired) return exactRepaired;
    const ins = click.insertionCode ?? '';
    return residues.find(
        (r) => r.auth_chain === click.authAsymId && r.auth_seq === click.authSeqId && (r.ins_code || '') === ins,
    ) ?? null;
}
