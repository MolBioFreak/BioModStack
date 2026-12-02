import {
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalRenderParams,
    type OntSignalViewerIgvUpdateState,
    type OntSignalViewerSession,
    type OntSignalViewMode,
    type OntSignalWorkbenchCapabilities,
} from '../../../lib/api';
import { type AlignmentSession } from '../../../lib/ngsAlignmentSession';
import { type AlignmentReadLocus } from '../../../lib/ngsAlignmentViewer';

export const TERMINAL_STATES = new Set(['ready', 'failed', 'cancelled']);

export const VIEW_WORDS: Record<string, string> = {
    requested: 'Waiting to start',
    running: 'Drawing…',
    publishing: 'Drawing…',
    ready: 'Ready',
    failed: 'Failed',
    cancelled: 'Cancelled',
};

export type WorkbenchViewMode = OntSignalViewMode | 'raw_waveform' | 'ideal_comparison';

export interface ReadAndSignalWorkbenchProps {
    datasetId: string;
    runId: string;
    observedGeneration: number;
    alignmentJobId: string;
    alignmentSession: AlignmentSession | null;
    referenceRevisionId: string | null;
    currentLocus: AlignmentReadLocus | null;
    viewerSession: OntSignalViewerSession | null;
    igvState: OntSignalViewerIgvUpdateState;
    onViewerSessionChange: (session: OntSignalViewerSession) => void;
    onNavigateIgv: (contig: string, start: number, end: number, source: string) => void;
}

export interface SquiggleStep {
    text: string;
    action: OntSignalMappingMode | null;
    button?: string;
}

export function message(reason: unknown): string {
    return reason instanceof Error ? reason.message : String(reason);
}

export function stateBadge(state: string): string {
    if (state === 'ready' || state === 'independent') return 'bg-[color-mix(in_srgb,var(--success)_20%,transparent)] text-[var(--success)]';
    if (state === 'preparable' || state === 'requested' || state === 'running') return 'bg-[color-mix(in_srgb,var(--warning)_20%,transparent)] text-[var(--warning)]';
    if (state === 'failed' || state === 'unavailable') return 'bg-[color-mix(in_srgb,var(--error)_20%,transparent)] text-[var(--error)]';
    return 'bg-[var(--bg-tertiary)] text-[var(--text-secondary)]';
}

export function integer(value: string): number | null {
    const parsed = Number(value);
    return Number.isInteger(parsed) && parsed >= 1 ? parsed : null;
}

export function isRenderParams(value: unknown): value is OntSignalRenderParams {
    if (!value || typeof value !== 'object') return false;
    const candidate = value as Partial<OntSignalRenderParams>;
    return (candidate.strand === 'forward' || candidate.strand === 'reverse')
        && (candidate.signal_units === 'pA' || candidate.signal_units === 'raw_adc')
        && ['none', 'medmad', 'znorm', 'scaledpA'].includes(String(candidate.scale));
}

// Native Bokeh CustomJS compiles callbacks on the first pan/zoom. Evaluation is
// confined to the opaque-origin, network-denied allow-scripts-only iframe; never
// add allow-same-origin or apply this policy to the application document.
export const GOVERNED_HTML_CSP = [
    "default-src 'none'",
    "base-uri 'none'",
    "connect-src 'none'",
    'font-src data:',
    "form-action 'none'",
    "frame-src 'none'",
    'img-src data:',
    "media-src 'none'",
    "object-src 'none'",
    "script-src 'unsafe-inline' 'unsafe-eval'",
    "style-src 'unsafe-inline'",
    "worker-src 'none'",
    "navigate-to 'none'",
].join('; ');

export function readHtmlBlob(blob: Blob): Promise<string> {
    if (typeof blob.text === 'function') return blob.text();
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.addEventListener('load', () => resolve(String(reader.result || '')));
        reader.addEventListener('error', () => reject(reader.error || new Error('Governed HTML could not be decoded.')));
        reader.readAsText(blob);
    });
}

export function isJobRunning(job: { state: string } | null): boolean {
    return Boolean(job && !TERMINAL_STATES.has(job.state));
}

export function computeSquiggleStep(params: {
    activeRawRepresentationId: string | null;
    compatibleSource: OntMoveTableSource | null;
    compatibleProfile: OntSignalMappingProfile | null;
    capabilities: OntSignalWorkbenchCapabilities | null;
    calibration: OntSignalCalibrationJob | null;
    readMapping: OntSignalMappingJob | null;
    referenceMapping: OntSignalMappingJob | null;
    canPrepareReference: boolean;
}): SquiggleStep | null {
    const {
        activeRawRepresentationId,
        compatibleSource,
        compatibleProfile,
        capabilities,
        calibration,
        readMapping,
        referenceMapping,
        canPrepareReference,
    } = params;
    if (!activeRawRepresentationId || !compatibleSource) {
        return capabilities ? { text: 'Squiggle views need this file as indexed BLOW5 and its basecalls with move tables.', action: null } : null;
    }
    if (isJobRunning(calibration)) return { text: `Measuring signal timing on ${calibration!.sample_count} reads…`, action: null };
    if (isJobRunning(readMapping)) return { text: 'Lining the signal up with each read…', action: null };
    if (isJobRunning(referenceMapping)) return { text: 'Lining the signal up with the reference…', action: null };
    if (readMapping?.state !== 'ready') {
        if (!compatibleProfile && calibration?.state === 'ready' && calibration.artifact) {
            return {
                text: `Signal timing measured on ${calibration.artifact.sample_selection.selected_count.toLocaleString()} reads (k-mer ${calibration.artifact.recommended_kmer_length}, offset ${calibration.artifact.recommended_signal_move_offset}).`,
                action: 'signal_to_read',
                button: 'Use it and prepare squiggle views',
            };
        }
        return { text: 'Squiggle views are not prepared for this file yet.', action: 'signal_to_read', button: 'Prepare squiggle views' };
    }
    if (referenceMapping?.state !== 'ready' && canPrepareReference) {
        return { text: 'Read views are ready. Reference and pileup views need one more step.', action: 'signal_to_reference', button: 'Prepare reference views' };
    }
    return null;
}
