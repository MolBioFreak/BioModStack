/** Presentation only: persisted names and scientific identities are never changed. */
export interface PredictionLabelInput {
    name: string;
    pdb_path?: string | null;
    native_sample?: {
        producer_sample?: unknown;
        producer_rank?: unknown;
        producer_partition?: unknown;
        seed?: unknown;
        sample?: unknown;
        [key: string]: unknown;
    } | null;
    provenance?: Record<string, unknown> | null;
}

export interface ParsedPredictionSeedSample {
    seed: number | null;
    sample: number | null;
    rank: number | null;
}

const asFiniteInt = (value: unknown): number | null => {
    if (typeof value === 'number' && Number.isInteger(value) && Number.isFinite(value)) return value;
    if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Number.parseInt(value.trim(), 10);
    return null;
};

const asRecord = (value: unknown): Record<string, unknown> | null =>
    value != null && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : null;

const extractSeedFromText = (text: string): number | null => {
    const direct = /(?:^|[/_.\-\s])seed[_-]?(\d+)(?=$|[/_.\-\s])/i.exec(text);
    if (direct?.[1]) return Number.parseInt(direct[1], 10);
    const compact = /(?:^|[/_.\-\s])s(\d+)[_-](?:sample|model|pred(?:iction)?)/i.exec(text);
    if (compact?.[1]) return Number.parseInt(compact[1], 10);
    return null;
};

const extractSampleFromText = (text: string): number | null => {
    const match = /(?:^|[/_.\-\s])(?:sample|prediction|model)[_-]?(\d+)(?=$|[/_.\-\s])/i.exec(text);
    return match?.[1] ? Number.parseInt(match[1], 10) : null;
};

/** Parse seed and sample indices from design name, structure path, and native producer metadata. */
export function extractPredictionSeedSample(design: PredictionLabelInput): ParsedPredictionSeedSample {
    const nativeSample = design.native_sample ?? null;
    const nativeProducer = asRecord(design.provenance?.native_producer);
    const texts = [
        typeof nativeSample?.producer_sample === 'string' ? nativeSample.producer_sample : '',
        typeof nativeSample?.producer_partition === 'string' ? nativeSample.producer_partition : '',
        typeof nativeProducer?.producer_sample === 'string' ? nativeProducer.producer_sample : '',
        design.name || '',
        design.pdb_path || '',
    ].filter(Boolean);

    let seed =
        asFiniteInt(nativeSample?.seed)
        ?? asFiniteInt(nativeProducer?.seed)
        ?? asFiniteInt(design.provenance?.seed);
    if (seed === null) {
        for (const text of texts) {
            const parsed = extractSeedFromText(text);
            if (parsed !== null) {
                seed = parsed;
                break;
            }
        }
    }

    let sample =
        asFiniteInt(nativeSample?.sample)
        ?? asFiniteInt(nativeProducer?.sample)
        ?? asFiniteInt(design.provenance?.sample);
    if (sample === null) {
        for (const text of texts) {
            const parsed = extractSampleFromText(text);
            if (parsed !== null) {
                sample = parsed;
                break;
            }
        }
    }

    const rank = asFiniteInt(nativeSample?.producer_rank) ?? asFiniteInt(nativeProducer?.producer_rank);
    return { seed, sample, rank };
}

export function predictionDisplayLabel(design: PredictionLabelInput, index?: number): string {
    const { seed, sample, rank } = extractPredictionSeedSample(design);

    if (seed !== null) {
        const sampleNumber = sample !== null ? sample + 1 : rank !== null ? rank + 1 : index != null ? index + 1 : null;
        return sampleNumber !== null ? `s${seed} · #${sampleNumber}` : `s${seed}`;
    }

    const rawName = (design.name || '').trim();
    const isGenericZeroLabel = /^(?:sample|model|prediction)[_\s-]*0$/i.test(rawName);
    const looksHashedOrLong = /[a-f0-9]{24,}|[a-f0-9]{8}-[a-f0-9-]{27,}/i.test(rawName) || rawName.length > 80;
    if (rawName && !looksHashedOrLong && !isGenericZeroLabel) {
        return rawName;
    }

    if (sample !== null) {
        if (sample === 0 && index != null && index > 0) return `Prediction #${index + 1}`;
        return `Prediction #${sample + 1}`;
    }
    if (index != null) return `Prediction #${index + 1}`;
    if (rank !== null) return `Prediction #${rank + 1}`;
    return 'Selected prediction';
}

export function predictionJobLabel(job: { name: string; model_id: string }): string {
    const validation = job.name.match(/^(.+?)[-_]design_l\d+_[a-f0-9]+_candidate(\d+)$/i);
    if (validation) return `${validation[1].replace(/[-_]+/g, ' ')} · candidate ${validation[2]}`;
    if (!/[a-f0-9]{24,}|[a-f0-9]{8}-[a-f0-9-]{27,}/i.test(job.name)) return job.name;
    const model = ({ protenix: 'Protenix', boltz2: 'Boltz-2', boltz_cp_experimental: 'Fold-CP', esmfold2: 'ESMFold2' } as Record<string, string>)[job.model_id];
    return model ? `${model} prediction` : job.name;
}
