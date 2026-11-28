import {
    buildFrustratometerLaunchParams,
} from './frustratometer/frustratometerLaunchParams';
import type { FrustratometerSettings } from '../lib/frustratometerApi';

export const buildAntibodyContinuationParamOverrides = (
    overrides: Record<string, unknown>,
    frustratometerEnabled: boolean,
    frustratometerSettings: FrustratometerSettings,
): Record<string, unknown> => ({
    ...overrides,
    ...buildFrustratometerLaunchParams(frustratometerEnabled, frustratometerSettings),
});
