import type {
    ChainMetric,
    ContactMapData,
    Design,
    FampnnPsceChainMetric,
    IpsaeInterfaceAnalysis,
    PAEData,
    PersistedAnalysisRun,
    StructureAnalysis,
} from '../../lib/api';
import { buildMetricLayerFromExplicitMaps, type MolstarResidueMetricLayer } from '../../lib/molstar-metrics';
import type { parseScientificPae } from '../../lib/scientificViewerIdentity';
import type { MetricLayer } from '../../structureViewer/metrics/metricContracts.js';
import type { DerivedStructureComponent } from '../../structureViewer/contracts/complexAnalysis.js';
import { fampnnPsceColor, plddtColor, residueColorKey } from './helpers';

export type ScientificPaeResult = ReturnType<typeof parseScientificPae> | null;

export function buildFampnnPsceResidueColors(params: {
    effectiveColorMode: string;
    hasFampnnPsceProfile: boolean;
    fampnnPsceChainIds: string[];
    fampnnPsceChains: Record<string, FampnnPsceChainMetric>;
}): Map<string, { r: number; g: number; b: number }> | undefined {
    const { effectiveColorMode, hasFampnnPsceProfile, fampnnPsceChainIds, fampnnPsceChains } = params;
    if (effectiveColorMode !== 'fampnn_psce' || !hasFampnnPsceProfile) return undefined;
    const colorMap = new Map<string, { r: number; g: number; b: number }>();
    for (const chainId of fampnnPsceChainIds) {
        const chain = fampnnPsceChains[chainId];
        if (!chain) continue;
        for (let idx = 0; idx < chain.psce.length; idx++) {
            const residueNumber = chain.residue_numbers[idx];
            const value = chain.psce[idx];
            if (residueNumber == null || typeof value !== 'number') continue;
            colorMap.set(residueColorKey(chainId, residueNumber), fampnnPsceColor(value));
        }
    }
    return colorMap.size > 0 ? colorMap : undefined;
}

export function buildResidueMetricLayer(params: {
    selectedDesign: Design | null | undefined;
    effectiveColorMode: string;
    plddtResidueColors: Map<string, { r: number; g: number; b: number }> | undefined;
    chainMetrics: Record<string, ChainMetric>;
    conforNetsDefaultChainId: string | null;
    residueMetricNumbers: number[];
    plddtProfile: number[];
    conforNetsScalarPlddt: number | null;
    bfactorLabel: string;
    fampnnPsceResidueColors: Map<string, { r: number; g: number; b: number }> | undefined;
    fampnnPsceChainIds: string[];
    fampnnPsceChains: Record<string, FampnnPsceChainMetric>;
}): MolstarResidueMetricLayer | undefined {
    const {
        selectedDesign,
        effectiveColorMode,
        plddtResidueColors,
        chainMetrics,
        conforNetsDefaultChainId,
        residueMetricNumbers,
        plddtProfile,
        conforNetsScalarPlddt,
        bfactorLabel,
        fampnnPsceResidueColors,
        fampnnPsceChainIds,
        fampnnPsceChains,
    } = params;
    const source = selectedDesign?.id ? `design:${selectedDesign.id}` : 'design:unknown';
    if (effectiveColorMode === 'plddt' && plddtResidueColors) {
        const values = new Map<string, number>();
        for (const [chainId, metrics] of Object.entries(chainMetrics)) {
            metrics.residue_numbers.forEach((residueNumber, index) => {
                const value = metrics.plddt[index];
                if (Number.isFinite(value)) values.set(residueColorKey(chainId, residueNumber), value);
            });
        }
        if (conforNetsDefaultChainId) {
            residueMetricNumbers.forEach((residueNumber, index) => {
                const value = plddtProfile[index];
                if (Number.isFinite(value)) values.set(residueColorKey(conforNetsDefaultChainId, residueNumber), value);
            });
        }
        for (const key of plddtResidueColors.keys()) {
            if (!values.has(key) && Number.isFinite(conforNetsScalarPlddt)) {
                values.set(key, conforNetsScalarPlddt as number);
            }
        }
        return buildMetricLayerFromExplicitMaps({
            descriptor: {
                id: 'plddt',
                label: bfactorLabel,
                semanticType: 'confidence',
                units: 'score',
                direction: 'higher_is_better',
                range: [0, 100],
                source: 'BioModStack design analysis',
                provenance: { source, method: 'persisted chain_metrics/residue confidence' },
            },
            colors: plddtResidueColors,
            values,
        });
    }

    if (effectiveColorMode === 'fampnn_psce' && fampnnPsceResidueColors) {
        const values = new Map<string, number>();
        for (const chainId of fampnnPsceChainIds) {
            const chain = fampnnPsceChains[chainId];
            chain?.residue_numbers.forEach((residueNumber, index) => {
                const value = chain.psce[index];
                if (Number.isFinite(value)) values.set(residueColorKey(chainId, residueNumber), value);
            });
        }
        return buildMetricLayerFromExplicitMaps({
            descriptor: {
                id: 'fampnn-psce',
                label: 'FAMPNN pSCE',
                semanticType: 'distance',
                units: 'Å',
                direction: 'lower_is_better',
                source: 'BioModStack design analysis',
                provenance: { source, method: 'FAMPNN' },
            },
            colors: fampnnPsceResidueColors,
            values,
        });
    }
    return undefined;
}

export function buildPairMetricLayers(params: {
    chainMetrics: Record<string, ChainMetric>;
    contactMap: ContactMapData | null;
    paeData: PAEData | null;
    paeMatrix: number[][] | null;
    scientificPae: ScientificPaeResult;
    requiresBoundMetrics: boolean;
}): readonly MetricLayer[] {
    const { chainMetrics, contactMap, paeData, paeMatrix, scientificPae, requiresBoundMetrics } = params;
    const layers: MetricLayer[] = [];
    const maxPairs = 250_000;
    const indexedResidues = Object.keys(chainMetrics).sort().flatMap((chainId) => (
        chainMetrics[chainId]?.residue_numbers.map((residueNumber) => ({
            documentId: 'primary',
            labelAsymId: chainId,
            labelSeqId: residueNumber,
        })) ?? []
    ));
    const rowResidues = scientificPae?.status === 'ok' ? scientificPae.rows : indexedResidues;
    const columnResidues = scientificPae?.status === 'ok' ? scientificPae.columns : indexedResidues;
    if (paeMatrix && rowResidues.length === paeMatrix.length && (requiresBoundMetrics ? scientificPae?.status === 'ok' : paeData?.size === paeMatrix.length)) {
        const values = [];
        // Strict matrices are complete or visibly unavailable, never partial projections.
        // Oversized declared axes are passed through with no cells for renderer rejection.
        const strictPae = scientificPae?.status === 'ok';
        const densePae = strictPae && rowResidues.length * columnResidues.length > 4096;
        const pairLimit = densePae ? 0 : strictPae ? Infinity : maxPairs;
        for (let row = 0; row < paeMatrix.length && values.length < pairLimit; row += 1) {
            for (let column = 0; column < columnResidues.length && values.length < pairLimit; column += 1) {
                const value = paeMatrix[row]?.[column];
                values.push({
                    identity: { first: rowResidues[row]!, second: columnResidues[column]! },
                    value: typeof value === 'number' && Number.isFinite(value) ? value : null,
                    ...(typeof value === 'number' && Number.isFinite(value) ? {} : { missingness: 'unavailable' as const }),
                });
            }
        }
        layers.push({
            descriptor: {
                id: 'pae', label: 'Predicted aligned error', dimension: 'residue-pair-matrix',
                semantics: strictPae ? 'Native ordered spatial tokens; atom tokens remain distinct, no residue aggregation.' : undefined,
                units: 'Å', direction: 'lower_is_better', valueRange: [0, 32],
                projectionPolicy: 'none', normalization: 'none',
                palette: { colors: ['#2563eb', '#f8fafc', '#dc2626'], domain: [0, 32], missingColor: '#475569' },
                provenance: {
                    source: paeData?.source_mode ?? 'persisted PAE artifact',
                    artifactId: scientificPae?.status === 'ok' ? scientificPae.artifactSha256 : paeData?.confidence_file ?? undefined,
                    parameters: { admitted_pairs: densePae ? paeMatrix.length * columnResidues.length : values.length, total_pairs: paeMatrix.length * columnResidues.length, bounded: !densePae && values.length < paeMatrix.length * columnResidues.length },
                },
            },
            values,
            ...(scientificPae?.status === 'ok' ? { dataset: {
                datasetId: scientificPae.artifactSha256, descriptorId: 'pae',
                documentIds: [scientificPae.document.documentId],
                shape: [rowResidues.length, columnResidues.length] as const,
                rowAxis: rowResidues, columnAxis: columnResidues, matrixDirection: 'directed' as const,
                ...(densePae ? { matrix: paeMatrix } : {}),
            } } : {}),
        });
    }
    if (contactMap && contactMap.chain_ids.length === contactMap.size && contactMap.residue_numbers.length === contactMap.size) {
        const identities = contactMap.residue_numbers.map((residueNumber, index) => ({
            documentId: 'primary', labelAsymId: contactMap.chain_ids[index]!, labelSeqId: residueNumber,
        }));
        const values = [];
        for (let row = 0; row < contactMap.size && values.length < maxPairs; row += 1) {
            for (let column = 0; column < contactMap.size && values.length < maxPairs; column += 1) {
                const value = contactMap.distance_matrix[row]?.[column];
                values.push({
                    identity: { first: identities[row]!, second: identities[column]! },
                    value: typeof value === 'number' && Number.isFinite(value) ? value : null,
                    ...(typeof value === 'number' && Number.isFinite(value) ? {} : { missingness: 'unavailable' as const }),
                });
            }
        }
        layers.push({
            descriptor: {
                id: 'contact-distance', label: 'Cα contact distance', dimension: 'residue-pair-matrix',
                units: 'Å', direction: 'lower_is_better',
                valueRange: [0, 20], projectionPolicy: 'none', normalization: 'none',
                palette: { colors: ['#16a34a', '#facc15', '#dc2626'], domain: [0, 20], missingColor: '#475569' },
                provenance: { source: 'BioModStack contact-map analysis', parameters: { admitted_pairs: values.length, total_pairs: contactMap.size * contactMap.size, bounded: values.length < contactMap.size * contactMap.size } },
            },
            values,
        });
        const proximityThresholdAngstrom = 8;
        const maxProximities = 10_000;
        const proximities = [];
        for (let row = 0; row < contactMap.size && proximities.length < maxProximities; row += 1) {
            for (let column = row + 1; column < contactMap.size && proximities.length < maxProximities; column += 1) {
                if (contactMap.chain_ids[row] === contactMap.chain_ids[column]) continue;
                const distance = contactMap.distance_matrix[row]?.[column];
                if (typeof distance !== 'number' || !Number.isFinite(distance) || distance > proximityThresholdAngstrom) continue;
                const first = identities[row]!;
                const second = identities[column]!;
                proximities.push({
                    identity: {
                        annotationId: `ca-proximity:${first.labelAsymId}:${first.labelSeqId}:${second.labelAsymId}:${second.labelSeqId}`,
                        documentId: 'primary',
                        residues: [first, second],
                    },
                    value: distance,
                });
            }
        }
        if (proximities.length > 0) {
            layers.push({
                descriptor: {
                    id: 'interchain-ca-proximity',
                    label: `Inter-chain Cα proximity (≤${proximityThresholdAngstrom} Å)`,
                    dimension: 'geometry-annotation',
                    units: 'Å',
                    direction: 'neutral',
                    description: 'Display-only thresholding of persisted Cα distances. These records are proximities, not inferred hydrogen bonds, clashes, or chemical interactions.',
                    projectionPolicy: 'none',
                    normalization: 'none',
                    provenance: {
                        source: 'BioModStack persisted contact-map analysis',
                        parameters: {
                            threshold_angstrom: proximityThresholdAngstrom,
                            admitted: proximities.length,
                            bounded: proximities.length === maxProximities,
                        },
                    },
                },
                values: proximities,
            });
        }
    }
    return layers;
}

export function buildDerivedComponents(chainMetrics: Record<string, ChainMetric>): readonly DerivedStructureComponent[] {
    return Object.entries(chainMetrics ?? {}).map(([chainId, metric]) => ({
        documentId: 'primary',
        chainId,
        componentType: metric.type,
        length: metric.length,
        provenance: 'BioModStack persisted chain_metrics structure analysis',
        identityScope: 'derived-chain' as const,
    }));
}

export function buildInterfaceMetricLayers(params: {
    activeJobId: string | undefined;
    ipsaeInterface: IpsaeInterfaceAnalysis | null;
    ipsaeInterfaceRun: PersistedAnalysisRun<IpsaeInterfaceAnalysis> | null;
}): readonly MetricLayer[] {
    const { activeJobId, ipsaeInterface, ipsaeInterfaceRun } = params;
    if (ipsaeInterfaceRun?.status && ipsaeInterfaceRun.status !== 'completed') return [];
    if (!ipsaeInterface?.pair_scores?.length) return [];
    const fields = [
        { key: 'ipsae_d0res_max', id: 'ipsae-d0res-max', label: 'ipSAE residue-normalized maximum' },
        { key: 'ipsae_d0chn_max', id: 'ipsae-d0chn-max', label: 'ipSAE chain-normalized maximum' },
        { key: 'ipsae_d0dom_max', id: 'ipsae-d0dom-max', label: 'ipSAE domain-normalized maximum' },
    ] as const;
    return fields.flatMap(({ key, id, label }): MetricLayer[] => {
        const seenPairs = new Set<string>();
        let duplicatePairs = 0;
        const values = ipsaeInterface.pair_scores.flatMap((pair) => {
            const value = pair[key];
            if (typeof value !== 'number' || !Number.isFinite(value)) return [];
            const pairKey = `${pair.chain_1}\u0000${pair.chain_2}`;
            if (seenPairs.has(pairKey)) {
                duplicatePairs += 1;
                return [];
            }
            seenPairs.add(pairKey);
            return [{
                identity: {
                    documentId: 'primary',
                    firstChainId: pair.chain_1,
                    secondChainId: pair.chain_2,
                },
                value,
                provenance: {
                    source: 'BioModStack persisted interface-ipSAE analysis',
                    jobId: activeJobId,
                    artifactId: ipsaeInterfaceRun?.run_id ?? undefined,
                    parameters: { pair_type: pair.pair_type },
                },
            }];
        });
        if (values.length === 0) return [];
        return [{
            descriptor: {
                id,
                label,
                dimension: 'chain-pair-scalar',
                units: 'score',
                direction: 'higher_is_better',
                description: 'Persisted ipSAE interface score for the exact declared chain pair. This is not iPTM.',
                projectionPolicy: 'none',
                normalization: 'none',
                provenance: {
                    source: 'BioModStack persisted interface-ipSAE analysis',
                    jobId: activeJobId,
                    artifactId: ipsaeInterfaceRun?.run_id ?? undefined,
                    parameters: {
                        pae_cutoff: ipsaeInterface.pae_cutoff,
                        distance_cutoff: ipsaeInterface.dist_cutoff,
                        duplicate_pair_rows_not_admitted: duplicatePairs,
                    },
                },
            },
            values,
        }];
    });
}

export function buildStructureScalarMetricLayers(params: {
    activeJobId: string | undefined;
    selectedDesign: Design | null | undefined;
    structureAnalysis: StructureAnalysis | null;
}): readonly MetricLayer[] {
    const { activeJobId, selectedDesign, structureAnalysis } = params;
    const candidates: Array<{
        id: string;
        label: string;
        value: unknown;
        units: string | null;
        direction: 'higher_is_better' | 'lower_is_better' | 'neutral';
        range?: readonly [number, number];
        description: string;
    }> = [
        { id: 'ptm', label: 'pTM', value: selectedDesign?.ptm, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Predicted TM-score for the complete structure.' },
        { id: 'complex-iplddt', label: 'Complex ipLDDT', value: selectedDesign?.complex_iplddt, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Complex-level interface confidence reported by the structure producer.' },
        { id: 'complex-ipde', label: 'Complex ipDE', value: selectedDesign?.complex_ipde, units: 'Å', direction: 'lower_is_better', description: 'Complex-level predicted interface distance error.' },
        { id: 'ipsae', label: 'ipSAE', value: selectedDesign?.ipsae, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Interface predicted Structural Alignment Error score.' },
        { id: 'ipsae-min', label: 'ipSAE (min)', value: selectedDesign?.ipsae_min, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Symmetric minimum directional ipSAE across the interface.' },
        { id: 'pdockq', label: 'pDockQ', value: selectedDesign?.pdockq, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Predicted DockQ interface quality score.' },
        { id: 'pdockq2', label: 'pDockQ2', value: selectedDesign?.pdockq2, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Predicted DockQ2 multimer interface quality score.' },
        { id: 'lis', label: 'LIS', value: selectedDesign?.lis, units: 'score', direction: 'higher_is_better', range: [0, 1], description: 'Local Interaction Score from inter-chain PAE contacts.' },
        { id: 'ranking-score', label: 'Ranking Score', value: selectedDesign?.ranking_score, units: 'score', direction: 'higher_is_better', description: 'Producer ranking score for candidate ordering.' },
        { id: 'buried-sasa', label: 'Buried SASA', value: selectedDesign?.buried_sasa, units: 'Å²', direction: 'higher_is_better', description: 'Solvent-accessible surface area buried at the interface.' },
        { id: 'interface-ddg', label: 'Interface ΔΔG', value: selectedDesign?.interface_ddg, units: 'REU', direction: 'lower_is_better', description: 'Predicted interface binding free-energy change (lower is better).' },
        { id: 'gyration-radius', label: 'Radius of gyration', value: structureAnalysis?.gyration_radius, units: 'Å', direction: 'neutral', description: 'Radius of gyration computed by persisted structure analysis.' },
        { id: 'residue-count', label: 'Residue count', value: structureAnalysis?.residue_count, units: 'residues', direction: 'neutral', description: 'Total residues in the persisted structure analysis.' },
        { id: 'helix-percent', label: 'Helix content', value: structureAnalysis?.secondary_structure?.helix, units: '%', direction: 'neutral', range: [0, 100], description: 'Percentage of residues assigned as helix.' },
        { id: 'sheet-percent', label: 'Sheet content', value: structureAnalysis?.secondary_structure?.sheet, units: '%', direction: 'neutral', range: [0, 100], description: 'Percentage of residues assigned as sheet.' },
        { id: 'coil-percent', label: 'Coil content', value: structureAnalysis?.secondary_structure?.coil, units: '%', direction: 'neutral', range: [0, 100], description: 'Percentage of residues assigned as coil.' },
    ];
    return candidates.flatMap((candidate): MetricLayer[] => {
        if (typeof candidate.value !== 'number' || !Number.isFinite(candidate.value)) return [];
        return [{
            descriptor: {
                id: candidate.id,
                label: candidate.label,
                dimension: 'structure-scalar',
                units: candidate.units,
                direction: candidate.direction,
                description: candidate.description,
                projectionPolicy: 'none',
                normalization: 'none',
                ...(candidate.range ? { valueRange: candidate.range } : {}),
                provenance: {
                    source: candidate.id.startsWith('complex-') || candidate.id === 'ptm' || ['ipsae', 'ipsae-min', 'pdockq', 'pdockq2', 'lis', 'ranking-score', 'buried-sasa', 'interface-ddg'].includes(candidate.id)
                        ? 'Persisted design metric projection'
                        : 'BioModStack structure_summary analysis',
                    jobId: activeJobId,
                    artifactId: selectedDesign?.id,
                },
            },
            values: [{ identity: { documentId: 'primary' }, value: candidate.value }],
        }];
    });
}

export function buildSubunitMeanPlddtLayer(params: {
    activeJobId: string | undefined;
    selectedDesignId: string | undefined;
    chainMetrics: Record<string, ChainMetric>;
}): MetricLayer | null {
    const { activeJobId, selectedDesignId, chainMetrics } = params;
    const eligibleChains = Object.entries(chainMetrics).filter(([, metric]) => (
        typeof metric.avg_plddt === 'number'
        && Number.isFinite(metric.avg_plddt)
        && metric.residue_numbers.length > 0
    ));
    if (eligibleChains.length < 2) return null;
    return {
        descriptor: {
            id: 'subunit-mean-plddt',
            label: 'Subunit mean pLDDT',
            dimension: 'residue-scalar',
            units: 'score',
            direction: 'higher_is_better',
            description: 'Each chain is colored uniformly by its authoritative chain-level mean pLDDT.',
            valueRange: [0, 100],
            projectionPolicy: 'direct',
            normalization: 'none',
            provenance: {
                source: 'BioModStack persisted chain_metrics analysis',
                jobId: activeJobId,
                artifactId: selectedDesignId,
            },
        },
        values: eligibleChains.flatMap(([chainId, metric]) => metric.residue_numbers.map((residueNumber) => ({
            identity: {
                documentId: 'primary',
                labelAsymId: chainId,
                labelSeqId: residueNumber,
            },
            value: metric.avg_plddt as number,
            displayColor: plddtColor(metric.avg_plddt as number),
        }))),
    };
}
