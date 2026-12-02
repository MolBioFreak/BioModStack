import type { Design } from '../../lib/api';
import type {
    BoltzgenCluster,
    BoltzgenClusterMode,
    BoltzgenClusterSummary,
} from './types';

export const normalizeBoltzgenSequence = (value: unknown): string | null => {
    if (typeof value !== 'string') return null;
    const normalized = value.trim().toUpperCase().replace(/[^A-Z|]/g, '');
    return normalized || null;
};

export const collapseBoltzgenBinderSequence = (value: unknown): string | null => {
    const normalized = normalizeBoltzgenSequence(value);
    if (!normalized) return null;
    return normalized.replace(/\|/g, '');
};

export const sameLengthSequenceIdentity = (left: string, right: string): number => {
    if (!left || !right || left.length !== right.length) return 0;
    let matches = 0;
    for (let index = 0; index < left.length; index += 1) {
        if (left[index] === right[index]) matches += 1;
    }
    return matches / left.length;
};

export const medianMetric = (values: Array<number | null | undefined>): number | null => {
    const filtered = values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    if (filtered.length === 0) return null;
    const sorted = [...filtered].sort((a, b) => a - b);
    const middle = Math.floor(sorted.length / 2);
    if (sorted.length % 2 === 1) return sorted[middle];
    return (sorted[middle - 1] + sorted[middle]) / 2;
};

export const buildBoltzgenClusters = (designs: Design[], mode: BoltzgenClusterMode): BoltzgenClusterSummary => {
    const clusters: BoltzgenCluster[] = [];
    const exactSequenceKeys = new Set<string>();
    const cdrH3Keys = new Set<string>();
    const exactClusters = new Map<string, BoltzgenCluster>();
    const cdrH3Clusters = new Map<string, BoltzgenCluster>();
    const lengthBuckets = new Map<number, BoltzgenCluster[]>();

    for (const design of designs) {
        const binderSequence = collapseBoltzgenBinderSequence(design.binder_sequence);
        const cdrH3 = normalizeBoltzgenSequence(design.cdr_h3);

        if (binderSequence) exactSequenceKeys.add(binderSequence);
        if (cdrH3) cdrH3Keys.add(cdrH3);

        if (mode === 'exact_sequence') {
            const key = binderSequence ? `seq:${binderSequence}` : `missing:${design.id}`;
            const existing = exactClusters.get(key);
            if (existing) {
                existing.members.push(design);
                continue;
            }
            const cluster = { key, representative: design, members: [design], sequence: binderSequence, cdrH3 };
            exactClusters.set(key, cluster);
            clusters.push(cluster);
            continue;
        }

        if (mode === 'cdr_h3_exact') {
            const key = cdrH3 ? `cdrh3:${cdrH3}` : `missing:${design.id}`;
            const existing = cdrH3Clusters.get(key);
            if (existing) {
                existing.members.push(design);
                continue;
            }
            const cluster = { key, representative: design, members: [design], sequence: binderSequence, cdrH3 };
            cdrH3Clusters.set(key, cluster);
            clusters.push(cluster);
            continue;
        }

        const threshold = mode === 'identity_95' ? 0.95 : 0.90;
        if (!binderSequence) {
            clusters.push({
                key: `missing:${design.id}`,
                representative: design,
                members: [design],
                sequence: null,
                cdrH3,
            });
            continue;
        }

        const candidates = lengthBuckets.get(binderSequence.length) || [];
        const matchingCluster = candidates.find((cluster) =>
            cluster.sequence
            && cluster.sequence.length === binderSequence.length
            && sameLengthSequenceIdentity(cluster.sequence, binderSequence) >= threshold
        );
        if (matchingCluster) {
            matchingCluster.members.push(design);
            continue;
        }
        clusters.push({
            key: `${mode}:${clusters.length}:${design.id}`,
            representative: design,
            members: [design],
            sequence: binderSequence,
            cdrH3,
        });
        const bucket = lengthBuckets.get(binderSequence.length) || [];
        bucket.push(clusters[clusters.length - 1]);
        lengthBuckets.set(binderSequence.length, bucket);
    }

    const largestClusterSize = clusters.reduce((maxSize, cluster) => Math.max(maxSize, cluster.members.length), 0);
    return {
        clusters,
        totalCount: designs.length,
        uniqueCount: clusters.length,
        duplicateCount: Math.max(0, designs.length - clusters.length),
        largestClusterSize,
        uniqueSequenceCount: exactSequenceKeys.size,
        uniqueCdrH3Count: cdrH3Keys.size,
        medianConfidence: medianMetric(designs.map((design) => design.conf_score ?? design.plddt_overall)),
        medianAffinity: medianMetric(designs.map((design) => design.affinity_score)),
        medianBinderProbability: medianMetric(designs.map((design) => design.binder_probability)),
        medianBinderLength: medianMetric(designs.map((design) => design.binder_length)),
    };
};
