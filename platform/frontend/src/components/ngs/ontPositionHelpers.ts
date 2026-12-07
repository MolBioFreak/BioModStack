import type { OntLiveDevice } from '../../lib/api';

export function deviceTypeBadge(deviceType: string): { label: string; primary: boolean } {
    switch (deviceType.toLowerCase()) {
        case 'mk1d': return { label: 'Mk1D', primary: true };
        case 'mk1b': return { label: 'Mk1B', primary: true };
        case 'mk1c': return { label: 'Mk1C', primary: true };
        case 'gridion': return { label: 'GridION', primary: false };
        case 'p2_solo': return { label: 'P2 Solo', primary: false };
        case 'p2_integrated': return { label: 'P2 Integrated', primary: false };
        case 'promethion': return { label: 'PromethION', primary: false };
        case 'pebble': return { label: 'Pebble', primary: false };
        default: return { label: deviceType ? deviceType.toUpperCase() : 'ONT', primary: false };
    }
}

export function deviceStateLabel(device: OntLiveDevice): string {
    if (device.running) return 'position running';
    if (!device.flow_cell.present) return 'flow cell absent';
    return device.available_for_run ? 'available for run' : (device.state || 'not available');
}

export function formatPhase(phase?: string | null): string {
    if (!phase) return '';
    return phase
        .replace(/^PHASE_/, '')
        .replace(/^PROTOCOL_/, '')
        .toLowerCase()
        .replace(/_/g, ' ');
}

export function formatEpoch(epoch?: number | null): string {
    if (epoch == null || !Number.isFinite(epoch)) return '—';
    const ms = epoch > 1e12 ? epoch : epoch * 1000;
    try {
        return new Date(ms).toLocaleString();
    } catch {
        return '—';
    }
}

export function formatDuration(seconds?: number | null): string {
    if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—';
    const mins = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
}

export function errorDetail(error: unknown, fallback: string): string {
    if (error && typeof error === 'object') {
        const resp = (error as { response?: { data?: { detail?: unknown } } }).response;
        const detail = resp?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
        if (error instanceof Error) return error.message;
    }
    return fallback;
}
