import { defineConfig } from 'vitest/config';

export default defineConfig({
    cacheDir: process.env.BMS_VITE_CACHE_DIR ?? process.env.BMS_SCIENTIFIC_VITE_CACHE,
    test: {
        environment: 'jsdom',
        setupFiles: ['./tests/vitest/setup.ts'],
        include: [
            './tests/vitest/**/*.test.{ts,tsx}',
            './src/**/*.test.{ts,tsx}',
        ],
        exclude: [
            '**/node_modules/**',
            // Env-gated wire suites run via tests/vitest.scientific.config.ts or pnpm run test:structure-bytes
            './tests/vitest/boltzgenAnalyticsMounted.test.tsx',
            './tests/vitest/canonicalAnalyticsMounted.test.tsx',
            './tests/vitest/maturationEvidenceMounted.test.tsx',
            './tests/vitest/wp06ExecutionSettingsMounted.test.tsx',
            ...(process.env.BMS_STRUCTURE_BYTES_WIRE
                ? []
                : ['./tests/vitest/scientificStructureBytesMounted.test.tsx']),
        ],
    },
});
