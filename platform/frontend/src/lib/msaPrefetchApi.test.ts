import { afterEach, describe, expect, it } from 'vitest';
import { api } from './api/http';
import {
    buildMsaPrefetchSettings,
    cancelMsaPrefetchOperation,
    clampColabfoldBatchSize,
    computePrefetchProgressPercent,
    formatPrefetchEta,
    getMsaPrefetchOperation,
    importA3mToMsaCache,
    inspectMsaPrefetch,
    isMsaPrefetchTerminal,
    listMsaPrefetchOperations,
    resolveMsaPrefetchProvider,
    startMsaPrefetch,
    type MsaPrefetchOperation,
} from './msaPrefetchApi';

const originalAdapter = api.defaults.adapter;

afterEach(() => {
    api.defaults.adapter = originalAdapter;
});

const makeOp = (overrides: Partial<MsaPrefetchOperation> = {}): MsaPrefetchOperation => ({
    operation_id: 'op-123',
    status: 'running',
    provider: 'colabfold_api',
    endpoint: 'https://api.colabfold.com',
    batch_size: 16,
    total_unique: 20,
    cached: 8,
    missing: 15,
    completed: 3,
    failed: 0,
    ...overrides,
});

describe('msaPrefetchApi', () => {
    it('calls all 6 prefetch and import-a3m endpoints with exact contracts', async () => {
        const calls: Array<{ method?: string; url?: string; body?: unknown }> = [];
        api.defaults.adapter = async (config) => {
            const body = config.data ? JSON.parse(String(config.data)) : undefined;
            calls.push({ method: config.method, url: config.url, body });

            if (config.url === '/api/msa/prefetch/inspect') {
                return {
                    data: {
                        provider: 'colabfold_api',
                        endpoint: 'http://10.0.0.5:8080',
                        total_unique: 10,
                        cached: 4,
                        missing: 6,
                        recommended_batch_size: 100,
                        max_batch_size: 500,
                        can_batch_requests: true,
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (config.url === '/api/msa/prefetch/start') {
                return { data: makeOp({ operation_id: 'op/special 1' }), status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/prefetch') {
                return { data: { operations: [makeOp()] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/prefetch/op%2Fspecial%201') {
                return { data: makeOp({ operation_id: 'op/special 1', status: 'completed', cached: 20, completed: 15 }), status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/prefetch/op%2Fspecial%201/cancel') {
                return { data: { cancelled: true, operation: makeOp({ operation_id: 'op/special 1', status: 'cancelled' }) }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/msa/cache/import-a3m') {
                return { data: { imported: 2, already_cached: 1, errors: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 404, statusText: 'Not Found', headers: {}, config };
        };

        const inspected = await inspectMsaPrefetch({
            sequences: ['MKTII', 'ACDEF'],
            provider: 'colabfold_api',
            endpoint: 'http://10.0.0.5:8080',
        });
        expect(inspected.missing).toBe(6);

        const started = await startMsaPrefetch({
            sequences: ['MKTII', 'ACDEF'],
            provider: 'colabfold_api',
            endpoint: 'http://10.0.0.5:8080',
            batch_size: 128,
        });
        expect(started.operation_id).toBe('op/special 1');

        const listed = await listMsaPrefetchOperations();
        expect(listed).toHaveLength(1);

        const polled = await getMsaPrefetchOperation('op/special 1');
        expect(polled.status).toBe('completed');

        const cancelled = await cancelMsaPrefetchOperation('op/special 1');
        expect(cancelled.cancelled).toBe(true);
        expect(cancelled.operation.status).toBe('cancelled');

        const imported = await importA3mToMsaCache({
            provider: 'colabfold_api',
            endpoint: 'http://10.0.0.5:8080',
            entries: [{ a3m_text: '>q\nMKTII\n', source_name: 'q.a3m' }],
        });
        expect(imported).toEqual({ imported: 2, already_cached: 1, errors: [] });

        expect(calls.map((c) => `${c.method?.toUpperCase()} ${c.url}`)).toEqual([
            'POST /api/msa/prefetch/inspect',
            'POST /api/msa/prefetch/start',
            'GET /api/msa/prefetch',
            'GET /api/msa/prefetch/op%2Fspecial%201',
            'POST /api/msa/prefetch/op%2Fspecial%201/cancel',
            'POST /api/msa/cache/import-a3m',
        ]);
        expect(calls[1].body).toMatchObject({ batch_size: 128, endpoint: 'http://10.0.0.5:8080' });
    });

    it('returns empty array from listMsaPrefetchOperations when response lacks operations array', async () => {
        api.defaults.adapter = async (config) => ({ data: {}, status: 200, statusText: 'OK', headers: {}, config });
        expect(await listMsaPrefetchOperations()).toEqual([]);
    });

    it('formats ETA, progress, clamping, and provider/settings helpers cleanly', () => {
        expect(formatPrefetchEta(null)).toBe('');
        expect(formatPrefetchEta(-5)).toBe('');
        expect(formatPrefetchEta(42)).toBe('42s');
        expect(formatPrefetchEta(125)).toBe('2m 5s');
        expect(formatPrefetchEta(120)).toBe('2m');
        expect(formatPrefetchEta(3900)).toBe('1h 05m');

        expect(computePrefetchProgressPercent(makeOp({ status: 'running', missing: 10, completed: 4, failed: 1 }))).toBe(50);
        expect(computePrefetchProgressPercent(makeOp({ status: 'completed', missing: 10, completed: 10 }))).toBe(100);
        expect(isMsaPrefetchTerminal('running')).toBe(false);
        expect(isMsaPrefetchTerminal('completed')).toBe(true);
        expect(isMsaPrefetchTerminal('cancelled')).toBe(true);
        expect(isMsaPrefetchTerminal('failed')).toBe(true);

        expect(clampColabfoldBatchSize(0)).toBe(1);
        expect(clampColabfoldBatchSize(999)).toBe(500);
        expect(clampColabfoldBatchSize('64')).toBe(64);
        expect(resolveMsaPrefetchProvider('auto')).toBe('colabfold_api');
        expect(resolveMsaPrefetchProvider('neurosnap_api')).toBe('neurosnap_api');
        expect(buildMsaPrefetchSettings('colabfold_api', { colabfold_use_env: true }, { msa_neurosnap_max_sequences: 100 }))
            .toEqual({ colabfold_use_env: true });
        expect(buildMsaPrefetchSettings('neurosnap_api', { colabfold_use_env: true }, { msa_neurosnap_max_sequences: 100 }))
            .toEqual({ msa_neurosnap_max_sequences: 100 });
    });
});
