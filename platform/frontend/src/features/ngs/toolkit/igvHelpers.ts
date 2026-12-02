import type { IGV as IgvLibrary } from 'igv';
import {
    IGV_AUX_TRACK_MAX_RESERVED_FRACTION,
    IGV_AUX_TRACK_RESERVED_GUTTER_PX,
    IGV_INITIAL_FULL_LOCUS_MAX_BP,
    IGV_INITIAL_LOCUS_WINDOW_BP,
    IGV_READS_TRACK_BOTTOM_GUTTER_PX,
    IGV_READS_TRACK_MIN_HEIGHT_PX,
    IGV_READS_TRACK_MIN_WITHOUT_AUX_PX,
    IGV_REQUIRED_VERSION,
} from './types';

let igvLibraryPromise: Promise<{ igv: IgvLibrary; version: string }> | null = null;

export function parseSemver(version: string): [number, number, number] | null {
    const match = version.match(/^(\d+)\.(\d+)\.(\d+)/);
    if (!match) return null;
    return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function isVersionAtLeast(actual: string, required: string): boolean {
    const actualParts = parseSemver(actual);
    const requiredParts = parseSemver(required);
    if (!actualParts || !requiredParts) return false;
    for (let i = 0; i < 3; i += 1) {
        if (actualParts[i] > requiredParts[i]) return true;
        if (actualParts[i] < requiredParts[i]) return false;
    }
    return true;
}

export async function loadIgvLibrary(): Promise<{ igv: IgvLibrary; version: string }> {
    if (!igvLibraryPromise) {
        igvLibraryPromise = import('igv')
            .then((mod) => {
                const igv = mod.default;
                if (!igv || typeof igv.createBrowser !== 'function') {
                    throw new Error('IGV package loaded, but createBrowser is unavailable.');
                }
                const version = typeof igv.version === 'function' ? igv.version() : 'unknown';
                if (version !== 'unknown' && !isVersionAtLeast(version, IGV_REQUIRED_VERSION)) {
                    throw new Error(`Loaded IGV.js ${version}, but ${IGV_REQUIRED_VERSION}+ is required.`);
                }
                return { igv, version };
            })
            .catch((error) => {
                igvLibraryPromise = null;
                throw error instanceof Error ? error : new Error(String(error));
            });
    }
    return igvLibraryPromise;
}

export async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
    let timeoutHandle: number | null = null;
    try {
        return await Promise.race([
            promise,
            new Promise<T>((_, reject) => {
                timeoutHandle = window.setTimeout(() => reject(new Error(message)), timeoutMs);
            }),
        ]);
    } finally {
        if (timeoutHandle != null) {
            window.clearTimeout(timeoutHandle);
        }
    }
}

export async function detectInitialLocusFromFasta(fastaUrl: string | null): Promise<string | undefined> {
    if (!fastaUrl) return undefined;
    try {
        const response = await fetch(fastaUrl, {
            headers: { Range: 'bytes=0-2097151' },
        });
        if (!response.ok) return undefined;
        const text = await response.text();
        const lines = text.split(/\r?\n/);
        let chrom = '';
        let seqLen = 0;
        for (const rawLine of lines) {
            const line = rawLine.trim();
            if (!line) continue;
            if (line.startsWith('>')) {
                if (chrom) break;
                chrom = line.replace(/^>\s*/, '').split(/\s+/)[0] || '';
                continue;
            }
            if (!chrom) continue;
            seqLen += line.replace(/\s+/g, '').length;
            if (seqLen > IGV_INITIAL_FULL_LOCUS_MAX_BP) break;
        }
        if (!chrom) return undefined;
        if (seqLen > 0 && seqLen <= IGV_INITIAL_FULL_LOCUS_MAX_BP) {
            return `${chrom}:1-${seqLen}`;
        }
        return `${chrom}:1-${IGV_INITIAL_LOCUS_WINDOW_BP}`;
    } catch {
        return undefined;
    }
}

export function resolveIgvReadsTrackHeight(container: HTMLDivElement | null, auxiliaryTrackHeightPx = 0): number {
    const height = container?.clientHeight ?? 0;
    if (height <= 0) return IGV_READS_TRACK_MIN_WITHOUT_AUX_PX;
    if (auxiliaryTrackHeightPx <= 0) {
        return Math.max(IGV_READS_TRACK_MIN_WITHOUT_AUX_PX, Math.floor(height - IGV_READS_TRACK_BOTTOM_GUTTER_PX));
    }
    const reservedCap = Math.floor(height * IGV_AUX_TRACK_MAX_RESERVED_FRACTION);
    const reserved = Math.min(
        reservedCap,
        Math.max(0, Math.round(auxiliaryTrackHeightPx + IGV_AUX_TRACK_RESERVED_GUTTER_PX))
    );
    // Keep only a tiny gutter so alignment rows can consume nearly all available vertical space.
    return Math.max(IGV_READS_TRACK_MIN_HEIGHT_PX, Math.floor(height - reserved - IGV_READS_TRACK_BOTTOM_GUTTER_PX));
}

export function findIgvAlignmentTrack(browser: UntypedApiValue): UntypedApiValue | null {
    if (!browser || typeof browser.findTracks !== 'function') return null;
    const tracks = browser.findTracks((track: UntypedApiValue) => {
        if (!track) return false;
        const type = String(track.type || track.config?.type || '').toLowerCase();
        return type === 'alignment' || Boolean(track.alignmentTrack);
    });
    if (Array.isArray(tracks) && tracks.length > 0) return tracks[0];
    const byName = browser.findTracks('name', 'Aligned Reads');
    if (Array.isArray(byName) && byName.length > 0) return byName[0];
    return null;
}

export function applyIgvAlignmentOptionsToTrack(
    track: UntypedApiValue,
    options: { displayMode: string; colorBy: string; groupBy: string }
): void {
    if (!track) return;
    const bamTrack = track.alignmentTrack ? track : null;
    const alignmentTrack = bamTrack?.alignmentTrack || track.alignmentTrack || track;
    if (!alignmentTrack) return;

    const displayMode = options.displayMode.toUpperCase();
    // IGV alignment tracks use explicit "none" here; undefined falls back to default
    // (often pair-based coloring), which makes UI controls appear ineffective.
    const nextColorBy = options.colorBy || 'none';
    const nextGroupBy = options.groupBy === 'none' ? undefined : options.groupBy;
    const colorChanged = alignmentTrack.colorBy !== nextColorBy;
    const groupChanged = alignmentTrack.groupBy !== nextGroupBy;
    const trackView = alignmentTrack.trackView || bamTrack?.trackView || track.trackView;
    const targets = [alignmentTrack, bamTrack, track].filter((candidate, idx, arr) => (
        candidate && arr.indexOf(candidate) === idx
    ));

    if (typeof alignmentTrack.setDisplayMode === 'function') {
        alignmentTrack.setDisplayMode(displayMode);
    } else if (typeof track.setDisplayMode === 'function') {
        track.setDisplayMode(displayMode);
    } else {
        alignmentTrack.displayMode = displayMode;
        if (alignmentTrack.config) {
            alignmentTrack.config.displayMode = displayMode;
        }
        trackView?.checkContentHeight?.();
    }

    for (const target of targets) {
        try {
            target.colorBy = nextColorBy;
        } catch {
            // IGV 3.x exposes colorBy as a getter on BAMTrack; config remains mutable authority.
        }
        if (target.config) {
            target.config.colorBy = nextColorBy;
        }
        try {
            target.groupBy = nextGroupBy;
        } catch {
            // Keep load non-fatal when IGV exposes a read-only grouping accessor.
        }
        if (target.config) {
            target.config.groupBy = nextGroupBy;
        }
    }

    if (groupChanged) {
        const repackTarget = targets.find((candidate) => typeof candidate?.repackAlignments === 'function');
        if (repackTarget) {
            repackTarget.repackAlignments();
            return;
        }
    }

    if (groupChanged && typeof alignmentTrack.getCachedAlignmentContainers === 'function') {
        const containers = alignmentTrack.getCachedAlignmentContainers();
        const packTarget = targets.find((candidate) => typeof candidate?.setDisplayMode === 'function') || alignmentTrack;
        if (Array.isArray(containers)) {
            for (const container of containers) {
                if (container && typeof container.pack === 'function') {
                    container.pack(packTarget);
                }
            }
        }
        trackView?.checkContentHeight?.();
        return;
    }

    if (colorChanged || groupChanged) {
        trackView?.checkContentHeight?.();
    }
    trackView?.repaintViews?.();
}

export function resolveIgvAuxiliaryTrackHeight(browser: UntypedApiValue): number {
    if (!browser || typeof browser.findTracks !== 'function') return 0;
    const auxTracks = browser.findTracks((track: UntypedApiValue) => {
        if (!track) return false;
        const type = String(track.type || track.config?.type || '').toLowerCase();
        return type !== 'alignment' && type !== 'ruler' && type !== 'ideogram';
    });
    if (!Array.isArray(auxTracks) || auxTracks.length === 0) return 0;
    return auxTracks.reduce((sum: number, track: UntypedApiValue) => {
        const height = Number(track?.height ?? track?.config?.height);
        if (!Number.isFinite(height)) return sum + 42;
        return sum + Math.max(20, Math.round(height));
    }, 0);
}

export function resizeIgvAlignmentTrackToContainer(browser: UntypedApiValue, container: HTMLDivElement | null): void {
    const track = findIgvAlignmentTrack(browser);
    if (!track) return;
    const alignmentTrack = track.alignmentTrack || track;
    const trackView = alignmentTrack?.trackView || track?.trackView;
    if (!alignmentTrack || !trackView) return;

    const auxHeight = resolveIgvAuxiliaryTrackHeight(browser);
    const nextHeight = resolveIgvReadsTrackHeight(container, auxHeight);
    const currentHeight = Number(alignmentTrack.height ?? track.height ?? alignmentTrack.config?.height ?? 0);
    if (Number.isFinite(currentHeight) && Math.abs(currentHeight - nextHeight) < 2) return;

    alignmentTrack.height = nextHeight;
    if (alignmentTrack.config) {
        alignmentTrack.config.height = nextHeight;
    }
    if (track !== alignmentTrack) {
        track.height = nextHeight;
        if (track.config) {
            track.config.height = nextHeight;
        }
    }
    trackView.checkContentHeight?.();
    trackView.repaintViews?.();
}

export async function exitDocumentFullscreen(): Promise<void> {
    if (!document.fullscreenElement) return;
    await document.exitFullscreen();
}

